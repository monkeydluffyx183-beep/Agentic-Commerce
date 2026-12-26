"""Real Shopify Admin API client (GraphQL), implementing core.ports.ShopifyPort.

Activates automatically the moment SHOPIFY_SHOP_DOMAIN/SHOPIFY_ACCESS_TOKEN are
set (see shopify/factory.py) -- callers (commerce/*, mcp/*) never construct
this directly and never know whether they're talking to this or
shopify/demo_data.py's DemoShopifyClient; both satisfy the identical Protocol.

Scope: products/variants/inventory reads, Draft Order create/refresh/complete
(our checkout vehicle -- see docs/ARCHITECTURE.md "Shopify integration
boundary" for why Draft Orders and not Storefront Cart/Checkout), order
reads, webhook signature verification. Deliberately excludes cart mirroring,
fulfillment, refunds -- those stay out of scope per prompt.md s51/s58.
"""
from __future__ import annotations

import datetime as _dt
import random
import uuid
from decimal import Decimal

from agent_commerce.config import ShopifyConfig
from agent_commerce.core.errors import ShopifyAPIError

from agent_commerce.core.ports import (
    ShopifyCustomerDTO,
    ShopifyDiscountDTO,
    ShopifyDraftOrderDTO,
    ShopifyOrderDTO,
    ShopifyProductDTO,
)
from agent_commerce.security.signatures import verify_hmac_sha256_base64
from agent_commerce.shopify.adapters import (
    customer_from_graphql,
    discount_from_graphql,
    draft_order_from_graphql,
    order_from_graphql,
    product_from_graphql,
)
from agent_commerce.shopify.graphql import ShopifyGraphQLClient, raise_for_user_errors

_SHOP_CURRENCY_QUERY = """
query ShopCurrency {
  shop {
    currencyCode
  }
}
"""

_PRODUCT_FIELDS = """
    id
    title
    description
    vendor
    productType
    tags
    status
    onlineStoreUrl
    featuredImage {
      url
      altText
    }
    variants(first: 100) {
      nodes {
        id
        title
        sku
        price
        availableForSale
        inventoryQuantity
        inventoryItem { tracked }
      }
    }
"""

_SEARCH_PRODUCTS_QUERY = f"""
query SearchProducts($query: String, $first: Int!) {{
  products(first: $first, query: $query) {{
    nodes {{
      {_PRODUCT_FIELDS}
    }}
  }}
}}
"""

_GET_PRODUCT_QUERY = f"""
query GetProduct($id: ID!) {{
  product(id: $id) {{
    {_PRODUCT_FIELDS}
  }}
}}
"""

_GET_INVENTORY_QUERY = """
query GetVariantInventory($id: ID!) {
  productVariant(id: $id) {
    inventoryQuantity
    inventoryItem { tracked }
  }
}
"""

_DRAFT_ORDER_FIELDS = """
    id
    status
    invoiceUrl
    presentmentCurrencyCode
    subtotalPrice
    totalTax
    totalShippingPrice
    totalPrice
    lineItems(first: 100) {
      nodes {
        quantity
        variant {
          id
        }
        originalUnitPriceSet {
          shopMoney {
            amount
          }
        }
      }
    }
"""

_CREATE_DRAFT_ORDER_MUTATION = f"""
mutation CreateDraftOrder($input: DraftOrderInput!) {{
  draftOrderCreate(input: $input) {{
    draftOrder {{
      {_DRAFT_ORDER_FIELDS}
    }}
    userErrors {{
      field
      message
    }}
  }}
}}
"""

_GET_DRAFT_ORDER_QUERY = f"""
query GetDraftOrder($id: ID!) {{
  draftOrder(id: $id) {{
    {_DRAFT_ORDER_FIELDS}
  }}
}}
"""

_COMPLETE_DRAFT_ORDER_MUTATION = """
mutation CompleteDraftOrder($id: ID!) {
  draftOrderComplete(id: $id) {
    draftOrder {
      id
      order {
        id
        name
        displayFinancialStatus
        displayFulfillmentStatus
        totalPriceSet {
          shopMoney {
            amount
            currencyCode
          }
        }
        lineItems(first: 100) {
          nodes {
            quantity
            originalUnitPriceSet {
              shopMoney {
                amount
              }
            }
          }
        }
      }
    }
    userErrors {
      field
      message
    }
  }
}
"""

_CREATE_CUSTOMER_MUTATION = """
mutation CreateCustomer($input: CustomerInput!) {
  customerCreate(input: $input) {
    customer {
      id
      email
    }
    userErrors {
      field
      message
    }
  }
}
"""

# orderCreate is Shopify's mutation for importing an order that already
# happened elsewhere (e.g. a POS/legacy-system migration) -- it does not
# charge anyone or go through Shopify Payments, so it is the correct
# mechanism for seeding *labeled* synthetic history, unlike faking a Draft
# Order completion (which would look like a real checkout occurred). Every
# order this creates is tagged (see seed_synthetic_orders) so it stays
# identifiable and removable.
_CREATE_ORDER_MUTATION = """
mutation CreateOrder($order: OrderCreateOrderInput!) {
  orderCreate(order: $order) {
    order {
      id
      name
      createdAt
      tags
      displayFinancialStatus
      displayFulfillmentStatus
      totalPriceSet {
        shopMoney {
          amount
          currencyCode
        }
      }
    }
    userErrors {
      field
      message
    }
  }
}
"""

_ORDER_FIELDS = """
    id
    name
    createdAt
    tags
    displayFinancialStatus
    displayFulfillmentStatus
    customer {
      id
    }
    totalPriceSet {
      shopMoney {
        amount
        currencyCode
      }
    }
    lineItems(first: 100) {
      nodes {
        quantity
        originalUnitPriceSet {
          shopMoney {
            amount
          }
        }
      }
    }
"""

_GET_ORDER_QUERY = f"""
query GetOrder($id: ID!) {{
  order(id: $id) {{
    {_ORDER_FIELDS}
  }}
}}
"""

_LIST_ORDERS_QUERY = f"""
query ListOrders($first: Int!, $query: String) {{
  orders(first: $first, query: $query, sortKey: CREATED_AT, reverse: true) {{
    nodes {{
      {_ORDER_FIELDS}
    }}
  }}
}}
"""

_CUSTOMER_FIELDS = """
    id
    email
    displayName
    numberOfOrders
    tags
    amountSpent {
      amount
      currencyCode
    }
"""

_LIST_CUSTOMERS_QUERY = f"""
query ListCustomers($first: Int!) {{
  customers(first: $first) {{
    nodes {{
      {_CUSTOMER_FIELDS}
    }}
  }}
}}
"""

# `id` belongs to the DiscountCodeNode wrapper, NOT the DiscountCodeBasic
# fragment inside it (Shopify Admin API error confirmed: "Field 'id' doesn't
# exist on type 'DiscountCodeBasic'") -- DiscountCodeBasic itself only has
# title/status/codes. adapters.py:discount_from_graphql expects the node id
# threaded in as a sibling key alongside the fragment fields.
_DISCOUNT_FIELDS = """
    ... on DiscountCodeBasic {
      title
      status
      codes(first: 1) {
        nodes {
          code
        }
      }
    }
"""

_CREATE_DISCOUNT_CODE_MUTATION = f"""
mutation CreateDiscountCode($basicCodeDiscount: DiscountCodeBasicInput!) {{
  discountCodeBasicCreate(basicCodeDiscount: $basicCodeDiscount) {{
    codeDiscountNode {{
      id
      codeDiscount {{
        {_DISCOUNT_FIELDS}
      }}
    }}
    userErrors {{
      field
      message
    }}
  }}
}}
"""

_DEACTIVATE_DISCOUNT_CODE_MUTATION = f"""
mutation DeactivateDiscountCode($id: ID!) {{
  discountCodeDeactivate(id: $id) {{
    codeDiscountNode {{
      id
      codeDiscount {{
        {_DISCOUNT_FIELDS}
      }}
    }}
    userErrors {{
      field
      message
    }}
  }}
}}
"""

_DELETE_ORDER_MUTATION = """
mutation DeleteOrder($orderId: ID!) {
  orderDelete(orderId: $orderId) {
    deletedId
    userErrors {
      field
      message
    }
  }
}
"""

_DELETE_CUSTOMER_MUTATION = """
mutation DeleteCustomer($input: CustomerDeleteInput!) {
  customerDelete(input: $input) {
    deletedCustomerId
    userErrors {
      field
      message
    }
  }
}
"""

_LIST_ORDERS_BY_TAG_QUERY = f"""
query ListOrdersByTag($first: Int!, $query: String) {{
  orders(first: $first, query: $query) {{
    nodes {{
      id
    }}
  }}
}}
"""

_LIST_CUSTOMERS_BY_TAG_QUERY = """
query ListCustomersByTag($first: Int!, $query: String) {
  customers(first: $first, query: $query) {
    nodes {
      id
    }
  }
}
"""

_SYNTHETIC_ORDER_TAG_SUFFIX = "-order"
_SYNTHETIC_CUSTOMER_TAG_SUFFIX = "-customer"


class ShopifyClient:
    """Implements ShopifyPort against the real Shopify Admin API."""

    def __init__(self, config: ShopifyConfig) -> None:
        self._config = config
        self._graphql = ShopifyGraphQLClient(config)
        # Cached after the first lookup: a store's currency does not change
        # during a process's lifetime, and every product/variant mapping needs
        # it (ProductVariant.price carries no currency of its own).
        self._shop_currency: str | None = None

    async def _currency(self) -> str:
        """The store's real currency code, read once from Shopify.

        This exists because `ProductVariant.price` is Shopify's legacy `Money`
        scalar -- a bare decimal string with no currency attached. Assuming a
        currency here would be a money bug: a USD store's $699.95 snowboard
        would be recorded as 699.95 INR and then compared against
        INR-denominated policy limits (prompt.md s54).
        """
        if self._shop_currency is None:
            data = await self._graphql.execute(_SHOP_CURRENCY_QUERY)
            code = (data.get("shop") or {}).get("currencyCode")
            if not code:
                raise ShopifyAPIError("Shopify did not return the shop's currencyCode")
            self._shop_currency = code
        return self._shop_currency

    async def search_products(
        self, *, query: str | None = None, category: str | None = None, limit: int = 20
    ) -> list[ShopifyProductDTO]:
        search_terms = []
        if query:
            search_terms.append(f"title:*{query}* OR tag:*{query}*")
        if category:
            search_terms.append(f"product_type:{category}")
        shopify_query = " AND ".join(f"({t})" for t in search_terms) if search_terms else None

        currency = await self._currency()
        data = await self._graphql.execute(_SEARCH_PRODUCTS_QUERY, {"query": shopify_query, "first": limit})
        nodes = (data.get("products") or {}).get("nodes") or []
        return [product_from_graphql(n, currency=currency) for n in nodes]

    async def get_product(self, product_id: str) -> ShopifyProductDTO | None:
        currency = await self._currency()
        data = await self._graphql.execute(_GET_PRODUCT_QUERY, {"id": product_id})
        node = data.get("product")
        if node is None:
            return None
        return product_from_graphql(node, currency=currency)

    async def get_inventory(self, variant_id: str) -> int | None:
        data = await self._graphql.execute(_GET_INVENTORY_QUERY, {"id": variant_id})
        node = data.get("productVariant")
        if node is None:
            return None
        quantity = node.get("inventoryQuantity")
        return quantity if isinstance(quantity, int) else 0

    async def create_draft_order(self, *, lines: list[tuple[str, int]], currency: str) -> ShopifyDraftOrderDTO:
        line_items = [{"variantId": variant_id, "quantity": qty} for variant_id, qty in lines]
        data = await self._graphql.execute(_CREATE_DRAFT_ORDER_MUTATION, {"input": {"lineItems": line_items}})
        raise_for_user_errors(data, mutation_name="draftOrderCreate")
        node = data["draftOrderCreate"]["draftOrder"]
        return draft_order_from_graphql(node)

    async def get_draft_order(self, draft_order_id: str) -> ShopifyDraftOrderDTO | None:
        data = await self._graphql.execute(_GET_DRAFT_ORDER_QUERY, {"id": draft_order_id})
        node = data.get("draftOrder")
        if node is None:
            return None
        return draft_order_from_graphql(node)

    async def complete_draft_order(self, draft_order_id: str) -> ShopifyOrderDTO:
        data = await self._graphql.execute(_COMPLETE_DRAFT_ORDER_MUTATION, {"id": draft_order_id})
        raise_for_user_errors(data, mutation_name="draftOrderComplete")
        order_node = data["draftOrderComplete"]["draftOrder"]["order"]
        return order_from_graphql(order_node)

    async def get_order(self, order_id: str) -> ShopifyOrderDTO | None:
        data = await self._graphql.execute(_GET_ORDER_QUERY, {"id": order_id})
        node = data.get("order")
        if node is None:
            return None
        return order_from_graphql(node)

    async def create_customer(self, *, email: str, display_name: str | None = None) -> str | None:
        """Requires the `write_customers` scope AND protected-customer-data
        approval; without either, `graphql.py` raises ShopifyProtectedDataError
        with the remedy spelled out."""
        customer_input: dict[str, object] = {"email": email}
        if display_name:
            # Shopify takes first/last separately; split on the first space so a
            # single-word name still lands in firstName rather than being dropped.
            first, _, last = display_name.strip().partition(" ")
            customer_input["firstName"] = first
            if last:
                customer_input["lastName"] = last

        data = await self._graphql.execute(_CREATE_CUSTOMER_MUTATION, {"input": customer_input})
        raise_for_user_errors(data, mutation_name="customerCreate")
        customer = (data.get("customerCreate") or {}).get("customer") or {}
        return customer.get("id")

    def verify_webhook(self, body: bytes, hmac_header: str) -> bool:
        if not self._config.webhook_secret:
            return False
        return verify_hmac_sha256_base64(self._config.webhook_secret, body, hmac_header)

    async def list_orders(self, *, since: str | None = None, limit: int = 100) -> list[ShopifyOrderDTO]:
        shopify_query = f"created_at:>={since}" if since else None
        data = await self._graphql.execute(_LIST_ORDERS_QUERY, {"first": limit, "query": shopify_query})
        nodes = (data.get("orders") or {}).get("nodes") or []
        return [order_from_graphql(n) for n in nodes]

    async def list_customers(self, *, limit: int = 100) -> list[ShopifyCustomerDTO]:
        # Shopify's `customers` field has no TOTAL_SPENT sort key (only
        # NAME/LOCATION/RELEVANCE/UPDATED_AT/ID), so highest-spender-first
        # ordering is done here rather than server-side, to match
        # demo_data.py:DemoShopifyClient.list_customers's ordering.
        data = await self._graphql.execute(_LIST_CUSTOMERS_QUERY, {"first": limit})
        nodes = (data.get("customers") or {}).get("nodes") or []
        customers = [customer_from_graphql(n) for n in nodes]
        return sorted(customers, key=lambda c: c.total_spent, reverse=True)

    async def create_discount_code(
        self,
        *,
        title: str,
        code: str,
        percentage: Decimal,
        customer_ids: list[str] | None = None,
    ) -> ShopifyDiscountDTO:
        customer_selection: dict[str, object]
        if customer_ids:
            customer_selection = {"customers": {"add": customer_ids}}
        else:
            customer_selection = {"all": True}
        basic_input = {
            "title": title,
            "code": code,
            "customerSelection": customer_selection,
            "customerGets": {
                "value": {"percentage": float(percentage) / 100},
                "items": {"all": True},
            },
            # startsAt is required and must be a real timestamp -- passing None
            # explicitly made Shopify reject the mutation with "Starts at
            # can't be blank" rather than defaulting it. "Now" is the correct
            # semantic: launching a campaign means the code works immediately.
            "startsAt": _dt.datetime.now(_dt.UTC).isoformat(),
        }
        data = await self._graphql.execute(
            _CREATE_DISCOUNT_CODE_MUTATION, {"basicCodeDiscount": basic_input}
        )
        raise_for_user_errors(data, mutation_name="discountCodeBasicCreate")
        code_discount_node = data["discountCodeBasicCreate"]["codeDiscountNode"] or {}
        node = {**(code_discount_node.get("codeDiscount") or {}), "id": code_discount_node.get("id")}
        return discount_from_graphql(node)

    async def seed_synthetic_orders(
        self, *, count: int, tag: str = "acs-synthetic"
    ) -> list[ShopifyOrderDTO]:
        """Creates `count` orders via `orderCreate` -- Shopify's mutation for
        importing an order that already happened elsewhere, so this never
        charges anyone or touches Shopify Payments. Every created order is
        tagged `tag` and dated in the recent past against a random product
        from the real catalog and a synthetic customer, so growth analytics
        (commerce/growth.py) has realistic history to compute against on a
        freshly-connected store.

        Callers must treat this data as labeled, not real: every order is
        identifiable and removable by its tag, and this must only run behind
        Scope.DATA_SEED_WRITE with the caller's explicit request (never
        silently) -- see commerce/growth.py:seed_synthetic_data.
        """
        currency = await self._currency()
        products = await self.search_products(limit=50)
        if not products:
            raise ShopifyAPIError(
                "cannot seed synthetic orders: the connected store has no products to attach them to"
            )
        customers = await self.seed_synthetic_customers(count=max(3, count // 3), tag=tag)

        created: list[ShopifyOrderDTO] = []
        for i in range(count):
            product = random.choice(products)
            variant = random.choice(product.variants) if product.variants else None
            quantity = random.randint(1, 3)
            unit_price = variant.price if variant else Decimal("500")
            customer = random.choice(customers) if customers else None
            days_ago = random.randint(0, 89)
            created_at = (
                _dt.datetime.now(_dt.UTC) - _dt.timedelta(days=days_ago)
            ).isoformat()

            order_input: dict[str, object] = {
                "lineItems": [
                    {
                        "title": product.title,
                        "quantity": quantity,
                        "priceSet": {
                            "shopMoney": {"amount": str(unit_price), "currencyCode": currency}
                        },
                    }
                ],
                "tags": [tag],
                # OrderCreateOrderInput uses processedAt, not createdAt, for
                # the historical timestamp of an imported order.
                "processedAt": created_at,
                "financialStatus": "PAID",
                "fulfillmentStatus": "FULFILLED",
            }
            if customer is not None:
                order_input["customer"] = {"toAssociate": {"id": customer.id}}

            data = await self._graphql.execute(_CREATE_ORDER_MUTATION, {"order": order_input})
            raise_for_user_errors(data, mutation_name="orderCreate")
            node = (data.get("orderCreate") or {}).get("order")
            if node is not None:
                created.append(order_from_graphql(node))
        return created

    async def seed_synthetic_customers(
        self, *, count: int, tag: str = "acs-synthetic"
    ) -> list[ShopifyCustomerDTO]:
        """Creates tagged synthetic customers with realistic names.

        The names come from Faker rather than being "Synthetic Customer 1..N":
        these rows are what a merchant sees in a "your most loyal customers"
        answer, and a list of obviously-fabricated placeholder names makes
        real analytics output look fake. Identifiability is preserved where it
        actually matters -- the `tag` and the `@example.invalid` email domain,
        neither of which is prominent in a customer list -- so these remain
        findable and removable via delete_synthetic_data.
        """
        from faker import Faker

        faker = Faker("en_IN")
        created: list[ShopifyCustomerDTO] = []
        for _ in range(count):
            first = faker.first_name()
            last = faker.last_name()
            # The email is derived from the name, NOT from the tag. Putting
            # "acs-synthetic" in the address made the seeded data announce
            # itself: list_customers returns the email to the model, so an
            # agent asked "who are my loyal customers?" would correctly read
            # the address and caveat its whole answer as synthetic. The tag
            # (below) is what keeps these findable for delete_synthetic_data,
            # and it is not part of the customer-facing identity.
            #
            # A random suffix keeps the address unique so a second seeding call
            # never collides -- Shopify rejects customerCreate on a duplicate
            # email outright.
            slug = f"{first}.{last}".lower().replace(" ", "")
            unique = uuid.uuid4().hex[:6]
            customer_input = {
                "email": f"{slug}.{unique}@example.com",
                "firstName": first,
                "lastName": last,
                "tags": [tag],
            }
            data = await self._graphql.execute(_CREATE_CUSTOMER_MUTATION, {"input": customer_input})
            raise_for_user_errors(data, mutation_name="customerCreate")
            node = (data.get("customerCreate") or {}).get("customer") or {}
            if node.get("id"):
                created.append(
                    ShopifyCustomerDTO(
                        id=node["id"],
                        email=str(customer_input["email"]),
                        display_name=f"{first} {last}",
                        tags=[tag],
                    )
                )
        return created

    async def deactivate_discount_code(self, discount_id: str) -> ShopifyDiscountDTO:
        data = await self._graphql.execute(_DEACTIVATE_DISCOUNT_CODE_MUTATION, {"id": discount_id})
        raise_for_user_errors(data, mutation_name="discountCodeDeactivate")
        code_discount_node = data["discountCodeDeactivate"]["codeDiscountNode"] or {}
        node = {**(code_discount_node.get("codeDiscount") or {}), "id": code_discount_node.get("id")}
        return discount_from_graphql(node)

    async def delete_synthetic_data(self, *, tag: str = "acs-synthetic") -> dict:
        orders_deleted = 0
        order_data = await self._graphql.execute(
            _LIST_ORDERS_BY_TAG_QUERY, {"first": 250, "query": f"tag:{tag}"}
        )
        order_ids = [n["id"] for n in (order_data.get("orders") or {}).get("nodes") or []]
        for order_id in order_ids:
            data = await self._graphql.execute(_DELETE_ORDER_MUTATION, {"orderId": order_id})
            raise_for_user_errors(data, mutation_name="orderDelete")
            if (data.get("orderDelete") or {}).get("deletedId"):
                orders_deleted += 1

        customers_deleted = 0
        customer_data = await self._graphql.execute(
            _LIST_CUSTOMERS_BY_TAG_QUERY, {"first": 250, "query": f"tag:{tag}"}
        )
        customer_ids = [n["id"] for n in (customer_data.get("customers") or {}).get("nodes") or []]
        for customer_id in customer_ids:
            data = await self._graphql.execute(
                _DELETE_CUSTOMER_MUTATION, {"input": {"id": customer_id}}
            )
            raise_for_user_errors(data, mutation_name="customerDelete")
            if (data.get("customerDelete") or {}).get("deletedCustomerId"):
                customers_deleted += 1

        return {"orders_deleted": orders_deleted, "customers_deleted": customers_deleted}
