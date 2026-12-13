// Signed in netops shell: rail, app bar, page head and phone tab bar. Exact port of the frame of
// design/mockups/netops.html; the footer opens the approved account card (account-signout.html), which
// Jude asked for in netops too. Loaded lazily so netops.css never reaches the sign in page.
import { type ReactNode, useContext, useEffect, useRef } from "react";
// Page styles first: the account rules must come after them, as in the mockup.
import "../shared/styles/netops.css";
import "./pages/users.css";
import "./pages/person.css";
import "./pages/library.css";
import "./pages/questions.css";
import "./pages/activity.css";
import "./pages/quality.css";
import type { Me } from "../shared/session";
import { ACCOUNT_CARD_ID, AccountMenu, initials, sessionEnds } from "../shared/ui/AccountMenu";
import { Avatar } from "../shared/ui/Avatar";
import { Icon, Panda, ThemeSwitch, useCollapsed } from "../shared/ui/primitives";
import { inApp, NavContext } from "./nav";

export type Section = "overview" | "users" | "library" | "questions" | "quality" | "activity" | null;

type Props = {
  me: Me;
  title: string;
  /** The rail and tab bar entry marked as the current page. */
  active?: Section;
  /** The line under the page title. */
  sub?: ReactNode;
  /** Page actions after the theme switch and its divider (netops.html, netops-person.html). */
  actions?: ReactNode;
  /** The shared label count beside Library in the rail (netops-library.html); shown when known. */
  libraryCount?: number | null;
  /** Above the page head (the person page's way back to Users). */
  before?: ReactNode;
  children?: ReactNode;
};

type Entry = { path: string; icon: string; label: string; section?: Section; count?: "library" };

const MONITOR: Entry[] = [
  { path: "/", icon: "layout-dashboard", label: "Overview", section: "overview" },
  { path: "/questions", icon: "message-square", label: "Questions", section: "questions" },
  { path: "/quality", icon: "gauge", label: "Answer quality", section: "quality" },
];
const MANAGE: Entry[] = [
  { path: "/users", icon: "users", label: "Users", section: "users" },
  { path: "/library", icon: "library", label: "Library", section: "library", count: "library" },
];
const AUDIT: Entry[] = [{ path: "/activity", icon: "history", label: "Activity log", section: "activity" }];
const TABS: Entry[] = [
  { path: "/", icon: "layout-dashboard", label: "Overview", section: "overview" },
  { path: "/users", icon: "users", label: "Users", section: "users" },
  { path: "/library", icon: "library", label: "Library", section: "library" },
  { path: "/questions", icon: "message-square", label: "Questions", section: "questions" },
  { path: "/activity", icon: "more-horizontal", label: "More", section: "activity" },
];

/** The tab bar has no Answer quality tab: More stands for it, as netops-quality.html marks it. */
const tabOn = (e: Entry, active: Section) => !!e.section && (e.section === active || (e.section === "activity" && active === "quality"));

export default function Shell({ me, title, active = null, sub, actions, libraryCount = null, before, children }: Props) {
  const push = useContext(NavContext);
  const [collapsed, toggle] = useCollapsed("nav-collapsed", "admin");
  const anchor = useRef<HTMLButtonElement>(null);
  const sheet = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    document.title = `${title}, Cradle netops`;
  }, [title]);
  const avatar = initials(me);

  return (
    <>
      <div className="console">
        <nav className="nav photo-rail" aria-label="Netops">
          <div className="nav-head">
            <Panda mood="idle" size={30} />
            <span className="name hide-rail">Cradle</span>
            <span className="badge hide-rail">netops</span>
            <button
              className="btn btn-ghost btn-icon btn-sm"
              type="button"
              data-toggle="nav-collapsed"
              aria-label="Collapse sidebar"
              aria-expanded={!collapsed}
              onClick={toggle}
            >
              <Icon name="panel-left" />
            </button>
          </div>
          <div className="nav-sections">
            {(
              [
                ["Monitor", MONITOR],
                ["Manage", MANAGE],
                ["Audit", AUDIT],
              ] as const
            ).map(([label, entries]) => (
              <div className="nav-section" key={label}>
                <div className="nav-label">{label}</div>
                {entries.map((e) => (
                  <a
                    key={e.path}
                    className={e.section && e.section === active ? "on" : undefined}
                    href={e.path}
                    title={e.label}
                    onClick={(ev) => inApp(ev, push, e.path)}
                  >
                    <Icon name={e.icon} />
                    <span className="hide-rail">{e.label}</span>
                    {e.count === "library" && libraryCount !== null && <span className="count hide-rail">{libraryCount.toLocaleString("en-US")}</span>}
                  </a>
                ))}
              </div>
            ))}
          </div>
          <button
            className="who me-btn"
            type="button"
            popoverTarget={ACCOUNT_CARD_ID}
            aria-haspopup="menu"
            aria-expanded="false"
            title="Account"
            ref={anchor}
          >
            <Avatar url={me.avatar_url} initials={avatar} />
            <div className="hide-rail">
              <b>{me.email}</b>
              Session ends {sessionEnds(me)}
            </div>
            {/* Hidden in the collapsed rail: approved by Jude 2026-12-12. */}
            <Icon name="chevrons-up-down" size={16} className="hide-rail" />
          </button>
        </nav>

        <main className="page">
          <div className="appbar">
            <Panda mood="idle" size={28} />
            <span className="title">Cradle</span>
            <span className="pill olive" style={{ height: 24, fontSize: 11 }}>
              netops
            </span>
            <div className="end">
              <ThemeSwitch className="sky-switch sm" />
              <button className="avatar-btn" type="button" aria-label="Account" onClick={() => sheet.current?.showModal()}>
                <Avatar url={me.avatar_url} initials={avatar} style={{ width: 30, height: 30, fontSize: 11 }} />
              </button>
            </div>
          </div>
          {before}
          <div className="page-head">
            <div>
              <h1 className="h2 large">{title}</h1>
              {sub && <p className="small">{sub}</p>}
            </div>
            <div className="actions">
              <ThemeSwitch className="sky-switch" />
              {actions && (
                <>
                  <span className="vr" aria-hidden="true"></span>
                  {actions}
                </>
              )}
            </div>
          </div>
          {children}
        </main>
      </div>
      <nav className="tabbar material" aria-label="Netops">
        {TABS.map((e) => (
          <a key={e.label} href={e.path} className={tabOn(e, active) ? "on" : undefined} onClick={(ev) => inApp(ev, push, e.path)}>
            <Icon name={e.icon} size={22} />
            {e.label}
          </a>
        ))}
      </nav>

      <AccountMenu me={me} anchor={anchor} sheet={sheet} />
    </>
  );
}
