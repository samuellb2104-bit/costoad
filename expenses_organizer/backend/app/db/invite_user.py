"""Invites a client by email (for Samuel, as the platform operator).

Typical use: onboarding a new company. You type the person's email, name and their
company; Supabase emails them an invitation and they create their own password from
the link -- no password is ever chosen, typed or shared by you. The invitee becomes
the company's administrator ("owner") and can then invite their own team from the
"Usuarios" tab in the app.

Run with: .venv/Scripts/python.exe -m app.db.invite_user
"""
from __future__ import annotations

import sys

from fastapi import HTTPException

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.company import Company
from app.services.team_service import invite_member, normalize_email


def main() -> None:
    print("=== Invitar cliente a CostOad ===")
    print(f"El enlace de la invitacion llevara a: {settings.frontend_url}\n")
    try:
        email = normalize_email(input("Correo del cliente: "))
    except HTTPException as exc:
        print(exc.detail, file=sys.stderr)
        sys.exit(1)
    full_name = input("Nombre completo: ").strip()
    company_name = input("Nombre de la empresa (nueva o existente): ").strip()
    role = input("Rol [owner = administrador de la empresa / member] (owner): ").strip().lower() or "owner"
    if not full_name or not company_name or role not in {"owner", "member"}:
        print("Nombre, empresa y rol (owner/member) son obligatorios.", file=sys.stderr)
        sys.exit(1)

    with SessionLocal() as db:
        company = db.query(Company).filter(Company.name == company_name).first()
        if company is None:
            if input(f"La empresa '{company_name}' no existe. ¿Crearla? [s/N]: ").strip().lower() != "s":
                sys.exit(1)
            company = Company(name=company_name, contact_email=email)
            db.add(company)
            db.commit()
            db.refresh(company)
        try:
            member = invite_member(db, company.id, email=email, full_name=full_name, member_role=role)
        except HTTPException as exc:
            print(f"No se pudo invitar: {exc.detail}", file=sys.stderr)
            sys.exit(1)

    print(f"\nListo. Se envio la invitacion a {member.email} ({member.member_role} de '{company.name}').")
    print("Cuando abra el enlace del correo, creara su contrasena y entrara directo a CostOad.")
    print(f"company_id={company.id}")


if __name__ == "__main__":
    main()
