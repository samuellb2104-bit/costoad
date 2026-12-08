import { useState } from "react";
import type { FormEvent } from "react";
import { isSupabaseConfigured, supabase } from "../lib/supabaseClient";
import { BrandLogo } from "./Brand";
import { ThemeToggle } from "./ThemeToggle";

interface LoginProps {
  leaving?: boolean;
  /** Shown when the user arrived from an expired/used email link. */
  linkError?: string | null;
}

export function Login({ leaving = false, linkError = null }: LoginProps) {
  const [mode, setMode] = useState<"login" | "forgot">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(linkError);
  const [notice, setNotice] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  function switchMode(next: "login" | "forgot") {
    setMode(next);
    setError(null);
    setNotice(null);
  }

  async function handleLogin(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const { error: signInError } = await supabase.auth.signInWithPassword({ email, password });
      if (signInError) {
        setError("Correo o contraseña incorrectos.");
      }
    } finally {
      setSubmitting(false);
    }
  }

  async function handleForgot(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const { error: resetError } = await supabase.auth.resetPasswordForEmail(email.trim(), {
        redirectTo: window.location.origin,
      });
      if (resetError && resetError.status === 429) {
        setError("Ya se enviaron varios correos. Espera unos minutos antes de pedir otro.");
        return;
      }
      // Same message whether or not the email has an account, so this form can't be
      // used to find out who is a CostOad customer.
      setNotice("Si ese correo tiene una cuenta, te llegará un enlace para crear una nueva contraseña.");
    } finally {
      setSubmitting(false);
    }
  }

  const forgot = mode === "forgot";

  return (
    <div className="login-screen">
      <div className="login-theme">
        <ThemeToggle />
      </div>
      <form className={leaving ? "login-card leaving" : "login-card"} onSubmit={forgot ? handleForgot : handleLogin}>
        <h1 className="brand-heading">
          <BrandLogo height={40} />
          <span className="visually-hidden">CostOad</span>
        </h1>
        <p className="subtitle">
          {forgot ? "Te enviaremos un enlace a tu correo para crear una nueva contraseña." : "Inicia sesión para continuar."}
        </p>

        {!isSupabaseConfigured && (
          <p className="error-text">
            Falta configurar VITE_SUPABASE_URL / VITE_SUPABASE_ANON_KEY en frontend/.env.
          </p>
        )}

        <label>
          Correo
          <input
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            autoComplete="username"
            required
          />
        </label>

        {!forgot && (
          <label>
            Contraseña
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="current-password"
              required
            />
          </label>
        )}

        {error && <p className="error-text">{error}</p>}
        {notice && <p className="notice-text">{notice}</p>}

        <button type="submit" disabled={submitting || leaving || !isSupabaseConfigured || (forgot && notice !== null)}>
          {forgot
            ? submitting ? "Enviando..." : "Enviar enlace"
            : submitting ? "Ingresando..." : "Ingresar"}
        </button>

        <button type="button" className="link-button login-switch" onClick={() => switchMode(forgot ? "login" : "forgot")}>
          {forgot ? "Volver a iniciar sesión" : "¿Olvidaste tu contraseña?"}
        </button>
      </form>
    </div>
  );
}
