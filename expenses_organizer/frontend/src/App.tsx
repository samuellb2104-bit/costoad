import { useEffect, useRef, useState } from "react";
import type { Session } from "@supabase/supabase-js";
import { DocumentsTable } from "./components/DocumentsTable";
import { DuplicatesView } from "./components/DuplicatesView";
import { BrandLogo, Loader, Splash } from "./components/Brand";
import { ThemeToggle } from "./components/ThemeToggle";
import { resetSplash } from "./lib/splash";
import { Login } from "./components/Login";
import { SetPassword } from "./components/SetPassword";
import { TeamView } from "./components/TeamView";
import { getMe } from "./api/client";
import type { MeRead } from "./api/types";
import { Reports } from "./components/Reports";
import { UploadDocument } from "./components/UploadDocument";
import { VendorsView } from "./components/VendorsView";
import { initialAuthLinkIntent, supabase } from "./lib/supabaseClient";
import "./App.css";

const LOGIN_EXIT_MS = 320;

type View = "documents" | "vendors" | "duplicates" | "reports" | "team";
type PasswordMode = "invite" | "recovery" | null;

function App() {
  const [session, setSession] = useState<Session | null>(null);
  const [sessionLoaded, setSessionLoaded] = useState(false);
  const [splashDone, setSplashDone] = useState(false);
  const [loginLeaving, setLoginLeaving] = useState(false);
  const sessionRef = useRef<Session | null>(null);
  const [refreshSignal, setRefreshSignal] = useState(0);
  const [view, setView] = useState<View>("documents");
  const [selectedVendorId, setSelectedVendorId] = useState<string | undefined>(undefined);
  // Opened an invitation / recovery email: the link signed them in, but they still
  // have to choose their password before using the app.
  const [passwordMode, setPasswordMode] = useState<PasswordMode>(
    initialAuthLinkIntent.kind === "invite" || initialAuthLinkIntent.kind === "recovery"
      ? initialAuthLinkIntent.kind
      : null,
  );
  const linkError = initialAuthLinkIntent.kind === "error" ? initialAuthLinkIntent.message : null;
  const [me, setMe] = useState<MeRead | null>(null);

  useEffect(() => {
    function applySession(next: Session | null) {
      sessionRef.current = next;
      setSession(next);
    }

    let exitTimer: number | undefined;

    supabase.auth.getSession().then(({ data }) => {
      applySession(data.session);
      setSessionLoaded(true);
    });

    const { data: subscription } = supabase.auth.onAuthStateChange((event, newSession) => {
      if (event === "PASSWORD_RECOVERY") {
        setPasswordMode("recovery");
      }
      // A fresh sign-in from the login form: let the card fade out before the splash
      // takes over, instead of cutting straight to it.
      if (event === "SIGNED_IN" && newSession && !sessionRef.current) {
        sessionRef.current = newSession;
        setLoginLeaving(true);
        exitTimer = window.setTimeout(() => {
          setSession(newSession);
          setLoginLeaving(false);
        }, LOGIN_EXIT_MS);
        return;
      }
      window.clearTimeout(exitTimer);
      setLoginLeaving(false);
      if (!newSession) {
        setMe(null);
        setPasswordMode(null);
        setView("documents");
        // Reset only once the session is really gone: doing it on the button click
        // re-mounts the splash over the still-visible dashboard, which marks it as
        // seen again and makes the next login skip the animation.
        resetSplash();
        setSplashDone(false);
      }
      applySession(newSession);
    });

    return () => {
      window.clearTimeout(exitTimer);
      subscription.subscription.unsubscribe();
    };
  }, []);

  const userId = session?.user.id;
  useEffect(() => {
    if (!userId || passwordMode) return;
    let cancelled = false;
    getMe()
      .then((data) => {
        if (!cancelled) setMe(data);
      })
      .catch(() => {
        // Not fatal: the app works without it; only the "Usuarios" tab stays hidden.
      });
    return () => {
      cancelled = true;
    };
  }, [userId, passwordMode]);

  if (!sessionLoaded) {
    return (
      <div className="login-screen">
        <Loader />
      </div>
    );
  }

  if (!session) {
    return <Login leaving={loginLeaving} linkError={linkError} />;
  }

  if (passwordMode) {
    return (
      <SetPassword
        mode={passwordMode}
        email={session.user.email}
        onDone={() => {
          window.history.replaceState(null, "", window.location.pathname);
          setPasswordMode(null);
        }}
      />
    );
  }

  return (
    <div className="app">
      {!splashDone && <Splash onDone={() => setSplashDone(true)} />}
      <header>
        <div className="header-row">
          <h1>
            <BrandLogo height={34} />
            <span className="visually-hidden">Organizador de Egresos</span>
          </h1>
          <div className="header-actions">
            {me && (
              <span className="header-user" title={me.email}>
                {me.full_name} · {me.company_name}
              </span>
            )}
            <ThemeToggle />
            <button
              className="logout-button"
              onClick={() => supabase.auth.signOut()}
            >
              Cerrar sesion
            </button>
          </div>
        </div>
        <p className="subtitle">Sube tus facturas y recibos; la IA extrae proveedor, valor y fecha por ti.</p>
      </header>

      <nav className="view-tabs">
        <button className={view === "documents" ? "active" : ""} onClick={() => setView("documents")}>
          Documentos
        </button>
        <button className={view === "vendors" ? "active" : ""} onClick={() => setView("vendors")}>
          Proveedores
        </button>
        <button className={view === "duplicates" ? "active" : ""} onClick={() => setView("duplicates")}>
          Duplicados
        </button>
        <button className={view === "reports" ? "active" : ""} onClick={() => setView("reports")}>
          Reportes
        </button>
        {me?.can_manage_team && (
          <button className={view === "team" ? "active" : ""} onClick={() => setView("team")}>
            Usuarios
          </button>
        )}
      </nav>

      <div key={view} className="view">
      {view === "documents" && (
        <>
          <section>
            <UploadDocument onProcessed={() => setRefreshSignal((n) => n + 1)} />
          </section>

          <section>
            <h2>Documentos</h2>
            <DocumentsTable refreshSignal={refreshSignal} presetVendorId={selectedVendorId} />
          </section>
        </>
      )}

      {view === "vendors" && (
        <section>
          <h2>Proveedores</h2>
          <VendorsView
            refreshSignal={refreshSignal}
            onSelectVendor={(vendorId) => {
              setSelectedVendorId(vendorId);
              setView("documents");
            }}
          />
        </section>
      )}

      {view === "duplicates" && (
        <section>
          <h2>Egresos duplicados</h2>
          <DuplicatesView onChanged={() => setRefreshSignal((n) => n + 1)} />
        </section>
      )}

      {view === "reports" && (
        <section>
          <Reports refreshSignal={refreshSignal} />
        </section>
      )}

      {view === "team" && me?.can_manage_team && (
        <section>
          <h2>Usuarios de {me.company_name}</h2>
          <TeamView />
        </section>
      )}
      </div>
    </div>
  );
}

export default App;
