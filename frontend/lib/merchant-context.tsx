"use client";

import {
  createContext,
  ReactNode,
  useCallback,
  useContext,
  useEffect,
  useState,
} from "react";
import { api } from "./api";
import { Merchant } from "./types";

interface MerchantContextValue {
  merchants: Merchant[];
  selected: Merchant | null;
  selectedId: string | null;
  loading: boolean;
  error: string | null;
  selectMerchant: (id: string) => void;
  refresh: () => Promise<Merchant[]>;
}

const MerchantContext = createContext<MerchantContextValue | undefined>(
  undefined
);

const STORAGE_KEY = "acs_selected_merchant_id";

export function MerchantProvider({ children }: { children: ReactNode }) {
  const [merchants, setMerchants] = useState<Merchant[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const list = await api.get<Merchant[]>("/api/merchants");
      setMerchants(list);
      setSelectedId((current) => {
        if (current && list.some((m) => m.id === current)) return current;
        const stored =
          typeof window !== "undefined"
            ? window.localStorage.getItem(STORAGE_KEY)
            : null;
        if (stored && list.some((m) => m.id === stored)) return stored;
        return list[0]?.id ?? null;
      });
      return list;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load merchants");
      return [];
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const selectMerchant = useCallback((id: string) => {
    setSelectedId(id);
    if (typeof window !== "undefined") {
      window.localStorage.setItem(STORAGE_KEY, id);
    }
  }, []);

  const selected = merchants.find((m) => m.id === selectedId) ?? null;

  return (
    <MerchantContext.Provider
      value={{
        merchants,
        selected,
        selectedId,
        loading,
        error,
        selectMerchant,
        refresh,
      }}
    >
      {children}
    </MerchantContext.Provider>
  );
}

export function useMerchant(): MerchantContextValue {
  const ctx = useContext(MerchantContext);
  if (!ctx) throw new Error("useMerchant must be used within a MerchantProvider");
  return ctx;
}
