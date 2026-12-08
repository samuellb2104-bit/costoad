import { createClient } from "@supabase/supabase-js";

const supabaseUrl = import.meta.env.VITE_SUPABASE_URL;
const supabaseAnonKey = import.meta.env.VITE_SUPABASE_ANON_KEY;

export const isSupabaseConfigured = Boolean(supabaseUrl && supabaseAnonKey);

/** What an emailed auth link asked for, read from the URL *before* the Supabase client
 * starts: the client consumes the link's tokens and clears the URL hash on init, after
 * which there'd be no way to tell an invitation from a normal session restore.
 * - "invite": opened an invitation email -> must create their password.
 * - "recovery": opened a "forgot password" email -> must choose a new password.
 * - "error": the link was expired or already used. */
export type AuthLinkIntent =
  | { kind: "none" }
  | { kind: "invite" | "recovery" }
  | { kind: "error"; message: string };

function readAuthLinkIntent(): AuthLinkIntent {
  if (typeof window === "undefined") return { kind: "none" };
  const params = new URLSearchParams(window.location.hash.replace(/^#/, ""));
  const query = new URLSearchParams(window.location.search);
  const errorCode = params.get("error_code") ?? query.get("error_code");
  if (errorCode || params.get("error") || query.get("error")) {
    const expired = errorCode === "otp_expired";
    return {
      kind: "error",
      message: expired
        ? "El enlace del correo expiró o ya fue usado. Pide una nueva invitación o usa “¿Olvidaste tu contraseña?”."
        : "No se pudo validar el enlace del correo. Pide uno nuevo.",
    };
  }
  const type = params.get("type");
  if (type === "invite" || type === "recovery") return { kind: type };
  return { kind: "none" };
}

export const initialAuthLinkIntent = readAuthLinkIntent();

if (initialAuthLinkIntent.kind === "error" && typeof window !== "undefined") {
  // Don't leave the error in the address bar (or re-show it on reload).
  window.history.replaceState(null, "", window.location.pathname);
}

export const supabase = createClient(
  supabaseUrl || "https://placeholder.supabase.co",
  supabaseAnonKey || "placeholder-anon-key",
);
