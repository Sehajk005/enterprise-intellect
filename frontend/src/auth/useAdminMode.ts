import { useContext } from "react";
import {
  AdminModeContext,
  type AdminModeContextValue,
} from "./AdminModeContext";

export function useAdminMode(): AdminModeContextValue {
  const ctx = useContext(AdminModeContext);
  if (!ctx)
    throw new Error("useAdminMode must be used inside AdminModeProvider");
  return ctx;
}
