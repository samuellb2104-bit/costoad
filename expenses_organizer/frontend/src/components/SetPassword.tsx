import { useState } from "react";
import type { FormEvent } from "react";
import { supabase } from "../lib/supabaseClient";
import { BrandLogo } from "./Brand";
import { ThemeToggle } from "./ThemeToggle";

const MIN_PASSWORD_LENGTH = 8;

interface SetPasswordProps {
  /** "invite": first time, creating the password. "recovery": resetting a forgotten one. */
  mode: "invite" | "recovery";
  email?: string;
  onDone: () => void;
}

/** Shown after opening an invitation or password-recovery email: the link already
 * signed the person in, so all that's left is choosing their own password. */
export function SetPassword({ mode, email, onDone }: SetPasswordProps) {
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    if (password.length < MIN_PASSWORD_LENGTH) {
      setError(`La contraseña debe tener al menos ${MIN_PASSWORD_LENGTH} caracteres.`);
      return;
    }
    if (password !== confirm) {
      setError("Las contraseñas no coinciden.");
      return;
    }
    setSaving(true);
    try {
      const { error: updateError } = await supabase.auth.updateUser({ password });
      if (updateError) {
        setError(
          updateError.message.toLowerCase().includes("different")
            ? "La nueva contraseña debe ser distinta a la anterior."
            : "No se pudo guardar la contraseña. Pide un nuevo enlace e inténtalo de nuevo.",
        );
        return;
      }
      onDone();
    } finally {
      setSaving(false);
    }
  }

  const isInvite = mode === "invite";

  return (
    <div className="login-screen">
      <div className="login-theme">
        <ThemeToggle />
      </div>
      <form className="login-card" onSubmit={handleSubmit}>
        <h1 className="brand-heading">
          <BrandLogo height={40} />
          <span className="visually-hidden">CostOad</span>
        </h1>
        <p className="subtitle">
          {isInvite ? "¡Bienvenido! Crea tu contraseña para entrar a CostOad." : "Elige tu nueva contraseña."}
        </p>
        {email && <p className="login-email">{email}</p>}

        {/* Lets password managers save the new password under the right account. */}
        <input type="email" value={email ?? ""} autoComplete="username" readOnly hidden />

        <label>
          {isInvite ? "Contraseña" : "Nueva contraseña"}
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="new-password"
            minLength={MIN_PASSWORD_LENGTH}
            required
            autoFocus
          />
        </label>
        <label>
          Confirmar contraseña
          <input
            type="password"
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
            autoComplete="new-password"
            minLength={MIN_PASSWORD_LENGTH}
            required
          />
        </label>
        <p className="field-hint">Mínimo {MIN_PASSWORD_LENGTH} caracteres.</p>

        {error && <p className="error-text">{error}</p>}

        <button type="submit" disabled={saving}>
          {saving ? "Guardando..." : isInvite ? "Crear contraseña y entrar" : "Guardar y entrar"}
        </button>
      </form>
    </div>
  );
}
