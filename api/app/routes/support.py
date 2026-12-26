"""Customer-support REST surface (support/ package).

Four jobs, mirroring how the rest of the dashboard splits human vs agent
identity:

* ``POST /api/support/ask`` -- run one grounded support turn *as the
  caller's agent grant* (agent_id in the body, grant resolved server-side
  exactly like chat does). No LLM is involved: the deterministic workflow
  answers, and an escalated turn persists a ticket when the grant holds
  support:write.
* ``POST /api/support/tickets`` -- explicitly raise a ticket, either under
  an agent grant (agent_id) or, for a merchant owner testing their own
  store from the dashboard, under a synthetic owner context scoped to
  support:read/support:write/orders:read against their own merchant.
* ``GET /api/support/tickets`` -- the queue: admins see their merchants'
  tickets (the human inbox the escalation policy feeds), customers see
  only their own.
* ``GET``/``PATCH /api/support/tickets/{id}`` -- read one ticket (raiser or
  owning admin), and update its status/resolution (admin only, via
  service.update_ticket's state machine). Agents can never resolve.

Errors use the standard AgentCommerceError shape via main.py's handler.
"""
from __future__ import annotations

from agent_commerce.config import AppConfig
from agent_commerce.core.errors import NotFoundError, ValidationError
from agent_commerce.core.types import RequestContext, Scope, SupportTicketStatus, UserRole
from agent_commerce.db.models import Merchant, SupportTicket, User
from agent_commerce.support import service as support_svc
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.deps import current_admin, current_user, get_app_config, get_db, new_request_id
from api.app.routes.chat import _resolve_agent_context

router = APIRouter()


class SupportAskRequest(BaseModel):
    agent_id: str = Field(min_length=1, max_length=36)
    message: str = Field(min_length=1, max_length=2000)
    order_id: str | None = Field(default=None, max_length=64)
    idempotency_key: str | None = Field(default=None, max_length=128)


class CreateSupportTicketRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    subject: str | None = Field(default=None, max_length=255)
    intent: str | None = Field(default=None, max_length=50)
    order_id: str | None = Field(default=None, max_length=64)
    agent_id: str | None = Field(default=None, max_length=36)
    merchant_id: str | None = Field(default=None, max_length=36)
    idempotency_key: str | None = Field(default=None, max_length=128)


class UpdateSupportTicketRequest(BaseModel):
    status: str = Field(min_length=1, max_length=20)
    resolution_note: str | None = Field(default=None, max_length=4000)


def _parse_status(raw: str) -> SupportTicketStatus:
    try:
        return SupportTicketStatus(raw)
    except ValueError:
        raise ValidationError(f"unknown support ticket status {raw!r}", status=raw) from None


async def _owner_context(db: AsyncSession, user: User, merchant_id: str) -> RequestContext:
    """Synthetic ctx for a merchant owner acting on their own store from the
    dashboard (no agent grant involved). Scopes are the minimum the support
    service needs -- notably NOT approval/payment scopes."""
    merchant = await db.get(Merchant, merchant_id)
    if merchant is None or merchant.owner_user_id != user.id:
        raise NotFoundError(f"merchant {merchant_id} not found", merchant_id=merchant_id)
    return RequestContext(
        user_id=user.id,
        agent_id="",
        merchant_id=merchant.id,
        agent_grant_id="",
        scopes=frozenset({Scope.SUPPORT_READ, Scope.SUPPORT_WRITE, Scope.ORDERS_READ}),
        session_id="dashboard-support",
        request_id=new_request_id(),
    )


@router.post("/ask")
async def ask_support(
    req: SupportAskRequest,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
    config: AppConfig = Depends(get_app_config),
):
    """One deterministic support turn under the caller's agent grant."""
    _agent, _grant, ctx = await _resolve_agent_context(db, req.agent_id, user)
    return await support_svc.handle_support_message(
        db,
        ctx,
        message=req.message,
        order_id=req.order_id,
        config=config,
        idempotency_key=req.idempotency_key,
    )


@router.post("/tickets")
async def create_ticket(
    req: CreateSupportTicketRequest,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    if req.agent_id is not None:
        _agent, _grant, ctx = await _resolve_agent_context(db, req.agent_id, user)
    elif req.merchant_id is not None:
        ctx = await _owner_context(db, user, req.merchant_id)
    else:
        raise ValidationError("agent_id or merchant_id is required to raise a support ticket")
    return await support_svc.create_support_ticket(
        db,
        ctx,
        message=req.message,
        subject=req.subject,
        intent=req.intent,
        order_id=req.order_id,
        idempotency_key=req.idempotency_key,
    )


@router.get("/tickets")
async def list_tickets(
    merchant_id: str | None = Query(default=None, max_length=36),
    status: str | None = Query(default=None, max_length=20),
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(SupportTicket).order_by(SupportTicket.created_at.desc()).limit(100)
    if status is not None:
        stmt = stmt.where(SupportTicket.status == _parse_status(status))
    if user.role == UserRole.ADMIN:
        stmt = stmt.join(Merchant, Merchant.id == SupportTicket.merchant_id).where(
            Merchant.owner_user_id == user.id
        )
        if merchant_id is not None:
            stmt = stmt.where(SupportTicket.merchant_id == merchant_id)
    else:
        stmt = stmt.where(SupportTicket.user_id == user.id)
    rows = await db.scalars(stmt)
    tickets = [support_svc.serialize_ticket(t) for t in rows]
    return {"tickets": tickets, "count": len(tickets)}


async def _load_visible_ticket(db: AsyncSession, user: User, ticket_id: str) -> SupportTicket:
    ticket = await db.get(SupportTicket, ticket_id)
    if ticket is None:
        raise NotFoundError(f"support ticket {ticket_id} not found", support_ticket_id=ticket_id)
    if ticket.user_id == user.id:
        return ticket
    if user.role == UserRole.ADMIN:
        merchant = await db.get(Merchant, ticket.merchant_id)
        if merchant is not None and merchant.owner_user_id == user.id:
            return ticket
    raise NotFoundError(f"support ticket {ticket_id} not found", support_ticket_id=ticket_id)


@router.get("/tickets/{ticket_id}")
async def get_ticket(
    ticket_id: str,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
):
    ticket = await _load_visible_ticket(db, user, ticket_id)
    return support_svc.serialize_ticket(ticket)


@router.patch("/tickets/{ticket_id}")
async def update_ticket(
    ticket_id: str,
    req: UpdateSupportTicketRequest,
    user: User = Depends(current_admin),
    db: AsyncSession = Depends(get_db),
):
    return await support_svc.update_ticket(
        db,
        acting_user=user,
        request_id=new_request_id(),
        ticket_id=ticket_id,
        status=_parse_status(req.status),
        resolution_note=req.resolution_note,
    )
