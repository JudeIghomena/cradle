// Netops sign in. Exact port of design/mockups/netops-login.html (approved 2026-12-12),
// including the approved sign in result states.
import {
  GOOGLE_START,
  GoogleMark,
  Icon,
  Panda,
  SignInNotice,
  ThemeSwitch,
  useBodyClass,
  useSignInResult,
} from "../../shared/ui/primitives";
import "./login.css";

export function Login() {
  useBodyClass("page-netops-login");
  const result = useSignInResult();

  return (
    <>
      <div className="bg" aria-hidden="true"></div>
      <div className="aurora a1"></div>
      <div className="aurora a2"></div>
      <div className="grid-bg"></div>
      <ThemeSwitch />
      <main className="panel material">
        <div className="top rise d1">
          <Panda mood={result ? "unsure" : "idle"} size={30} />
          <span className="name">Cradle</span>
          <span className="badge">
            <Icon name="shield-check" size={13} />
            netops
          </span>
        </div>
        <div className="rise d2">
          <h1 className="h2">Admin console</h1>
          <p className="lead">Sign in with your dedicated admin Google account.</p>
        </div>
        <div className="notices">
          <SignInNotice
            code="refused"
            tone="risk"
            icon="ban"
            title="Account not approved"
            text="Only dedicated admin accounts on the approved list can enter netops. This attempt was recorded."
            shown={result === "refused"}
          />
          <SignInNotice
            code="try_again"
            tone="warn"
            icon="refresh-cw"
            title="Sign in didn't finish"
            text="The sign in took too long or was interrupted. Continue with Google to start again."
            shown={result === "try_again"}
          />
        </div>
        <div className="rise d3">
          <a className="btn btn-google" href={GOOGLE_START}>
            <GoogleMark />
            Continue with Google
          </a>
        </div>
        <div className="rules rise d4">
          <div>
            <Icon name="users" size={16} />
            Only approved admin accounts can enter. Personal accounts are refused.
          </div>
          <div>
            <Icon name="clock" size={16} />
            Sessions end after 2 hours.
          </div>
          <div>
            <Icon name="history" size={16} />
            Every admin action is recorded.
          </div>
        </div>
        <p className="foot">netops.cradlenest.app</p>
      </main>
    </>
  );
}
