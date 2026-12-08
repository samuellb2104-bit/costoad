import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { Loader } from "./Brand";
import { ApiError, inviteTeamMember, listTeamMembers, removeTeamMember, resendInvitation } from "../api/client";
import type { MemberRole, TeamMemberRead } from "../api/types";

const ROLE_LABELS: Record<string, string> = {
  owner: "Administrador",
  admin: "Administrador",
  member: "Usuario",
};

const STATUS_LABELS: Record<TeamMemberRead["status"], string> = {
  active: "Activo",
  pending: "Invitación pendiente",
  unknown: "Desconocido",
};

function errorMessage(err: unknown, fallback: string): string {
  return err instanceof ApiError ? err.message : fallback;
}

function formatDate(value: string | null): string {
  if (!value) return "—";
  return new Date(value).toLocaleDateString("es-CO", { day: "numeric", month: "short", year: "numeric" });
}

/** Company administrators invite their team by email and manage access. Invitees get
 * an email, open the link and create their own password -- nobody shares passwords. */
export function TeamView() {
  const [members, setMembers] = useState<TeamMemberRead[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<MemberRole>("member");
  const [inviting, setInviting] = useState(false);

  const [busyUserId, setBusyUserId] = useState<string | null>(null);
  const [confirmRemoveId, setConfirmRemoveId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      setMembers(await listTeamMembers());
    } catch (err) {
      setError(errorMessage(err, "No se pudieron cargar los usuarios."));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function handleInvite(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setNotice(null);
    setInviting(true);
    try {
      const member = await inviteTeamMember(email.trim(), fullName.trim(), role);
      setNotice(`Invitación enviada a ${member.email}. Le llegará un correo para crear su contraseña.`);
      setFullName("");
      setEmail("");
      setRole("member");
      await load();
    } catch (err) {
      setError(errorMessage(err, "No se pudo enviar la invitación."));
    } finally {
      setInviting(false);
    }
  }

  async function handleResend(member: TeamMemberRead) {
    setError(null);
    setNotice(null);
    setBusyUserId(member.user_id);
    try {
      await resendInvitation(member.user_id);
      setNotice(`Se reenvió la invitación a ${member.email}.`);
    } catch (err) {
      setError(errorMessage(err, "No se pudo reenviar la invitación."));
    } finally {
      setBusyUserId(null);
    }
  }

  async function handleRemove(member: TeamMemberRead) {
    setError(null);
    setNotice(null);
    setBusyUserId(member.user_id);
    try {
      await removeTeamMember(member.user_id);
      setConfirmRemoveId(null);
      setNotice(`${member.full_name} ya no tiene acceso. Sus documentos siguen en la empresa.`);
      await load();
    } catch (err) {
      setError(errorMessage(err, "No se pudo eliminar el usuario."));
    } finally {
      setBusyUserId(null);
    }
  }

  return (
    <div className="team-view">
      <form className="invite-form" onSubmit={handleInvite}>
        <h3>Invitar a un usuario</h3>
        <p className="field-hint">
          Le llegará un correo con un enlace para crear su propia contraseña y entrar a la empresa.
        </p>
        <div className="invite-fields">
          <label>
            Nombre
            <input value={fullName} onChange={(e) => setFullName(e.target.value)} maxLength={200} required />
          </label>
          <label>
            Correo
            <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} maxLength={255} required />
          </label>
          <label>
            Rol
            <select value={role} onChange={(e) => setRole(e.target.value as MemberRole)}>
              <option value="member">Usuario</option>
              <option value="owner">Administrador (puede invitar usuarios)</option>
            </select>
          </label>
          <button type="submit" className="export-button" disabled={inviting}>
            {inviting ? "Enviando..." : "Enviar invitación"}
          </button>
        </div>
      </form>

      {notice && <p className="notice-text">{notice}</p>}
      {error && <p className="error-text">{error}</p>}

      {loading ? (
        <Loader label="Cargando usuarios..." />
      ) : (
        <div className="table-scroll">
          <table className="vendors-table team-table">
            <thead>
              <tr>
                <th>Nombre</th>
                <th>Correo</th>
                <th>Rol</th>
                <th>Estado</th>
                <th>Último ingreso</th>
                <th aria-label="Acciones" />
              </tr>
            </thead>
            <tbody>
              {members.map((member) => {
                const busy = busyUserId === member.user_id;
                return (
                  <tr key={member.user_id}>
                    <td>
                      {member.full_name}
                      {member.is_current_user && <span className="you-tag"> (tú)</span>}
                    </td>
                    <td>{member.email}</td>
                    <td>{ROLE_LABELS[member.member_role] ?? member.member_role}</td>
                    <td>
                      <span className={`member-status member-status-${member.status}`}>
                        {STATUS_LABELS[member.status]}
                      </span>
                    </td>
                    <td>{formatDate(member.last_sign_in_at)}</td>
                    <td>
                      {!member.is_current_user && (
                        <div className="row-actions">
                          {member.status === "pending" && confirmRemoveId !== member.user_id && (
                            <button className="retry-button" disabled={busy} onClick={() => handleResend(member)}>
                              Reenviar
                            </button>
                          )}
                          {confirmRemoveId === member.user_id ? (
                            <>
                              <button className="delete-button" disabled={busy} onClick={() => handleRemove(member)}>
                                {busy ? "Eliminando..." : "Confirmar"}
                              </button>
                              <button className="retry-button" disabled={busy} onClick={() => setConfirmRemoveId(null)}>
                                Cancelar
                              </button>
                            </>
                          ) : (
                            <button
                              className="delete-button"
                              disabled={busy}
                              onClick={() => setConfirmRemoveId(member.user_id)}
                            >
                              Quitar acceso
                            </button>
                          )}
                        </div>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
