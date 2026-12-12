// React versions of the mockup helpers in design/mockups/ui.js. Each renders the same markup the mockup
// produced, so the approved CSS applies unchanged.
import { type CSSProperties, useEffect, useLayoutEffect, useState, useSyncExternalStore } from "react";
import { ICONS, type PandaMood, pandaSvg } from "./assets";

/** <i data-lucide="name" data-size="18"> in the mockups. */
export function Icon({
  name,
  size = 18,
  stroke = 2,
  className,
  style,
}: {
  name: string;
  size?: number;
  stroke?: number;
  className?: string;
  style?: CSSProperties;
}) {
  return (
    <svg
      style={style}
      className={className ? `lucide lucide-${name} ${className}` : `lucide lucide-${name}`}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={stroke}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      dangerouslySetInnerHTML={{ __html: ICONS[name] ?? "" }} // static path data from assets.ts
    />
  );
}

/** <span data-panda="mood" data-size="48"> in the mockups. */
export function Panda({ mood, size = 48, className }: { mood: PandaMood; size?: number; className?: string }) {
  return (
    <span
      className={className}
      data-panda={mood}
      data-size={size}
      dangerouslySetInnerHTML={{ __html: pandaSvg(mood, size) }} // static, built from constants only
    />
  );
}

const THEME_KEY = "cradle-theme";

function currentTheme(): "light" | "dark" {
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

// Every switch on the page follows <html data-theme>, so the app bar and top bar switches stay in step.
function onThemeChange(notify: () => void): () => void {
  const observer = new MutationObserver(notify);
  observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  return () => observer.disconnect();
}

/** The sky switch (sun and moon) from the mockups. theme.js has already applied the saved choice. */
export function ThemeSwitch({ className = "sky-switch corner-switch" }: { className?: string }) {
  const theme = useSyncExternalStore(onThemeChange, currentTheme);
  const toggle = () => {
    const next = theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try {
      localStorage.setItem(THEME_KEY, next);
    } catch {
      // Private mode: the choice lasts for this page only.
    }
  };
  return (
    <button
      className={className}
      type="button"
      role="switch"
      aria-checked={theme === "dark"}
      aria-label="Dark mode"
      data-theme-toggle=""
      onClick={toggle}
    >
      <span className="sky" aria-hidden="true">
        <i className="star s1"></i>
        <i className="star s2"></i>
        <i className="star s3"></i>
        <i className="cloud"></i>
      </span>
      <span className="knob" aria-hidden="true">
        <i className="crater c1"></i>
        <i className="crater c2"></i>
      </span>
    </button>
  );
}

export type SignInResult = "refused" | "try_again" | null;

/** Reads ?signin= once, then removes it from the address bar so a reload shows the plain page. */
export function useSignInResult(): SignInResult {
  const [result] = useState<SignInResult>(() => {
    const code = new URLSearchParams(window.location.search).get("signin");
    return code === "refused" || code === "try_again" ? code : null;
  });
  useEffect(() => {
    const url = new URL(window.location.href);
    if (url.searchParams.has("signin")) {
      url.searchParams.delete("signin");
      window.history.replaceState(null, "", url.pathname + url.search + url.hash);
    }
  }, []);
  return result;
}

/** Puts the page class on <body>, where the approved page CSS is scoped. */
export function useBodyClass(name: string) {
  useEffect(() => {
    document.body.classList.add(name);
    return () => document.body.classList.remove(name);
  }, [name]);
}

export const GOOGLE_START = "/api/auth/google/start";

/** The four colour Google mark used on both sign in pages. */
export function GoogleMark() {
  return (
    <svg width="20" height="20" viewBox="0 0 48 48" aria-hidden="true">
      <path
        fill="#FFC107"
        d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z"
      />
      <path
        fill="#FF3D00"
        d="M6.3 14.7l6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z"
      />
      <path
        fill="#4CAF50"
        d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z"
      />
      <path
        fill="#1976D2"
        d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.4-.4-3.5z"
      />
    </svg>
  );
}

/** The sign in result notice approved on 2026-12-12. Copy is passed in per host. */
export function SignInNotice({
  code,
  tone,
  icon,
  title,
  text,
  shown,
}: {
  code: string;
  tone: "risk" | "warn";
  icon: string;
  title: string;
  text: string;
  shown: boolean;
}) {
  return (
    <div className={`signin-notice ${tone}`} role="alert" data-signin={code} hidden={!shown}>
      <span className="ic">
        <Icon name={icon} size={16} />
      </span>
      <div>
        <b>{title}</b>
        <p>{text}</p>
      </div>
    </div>
  );
}

/** The collapsed panes saved for one app; anything unexpected in storage counts as none. */
function savedPanes(storageKey: string): string[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(storageKey) ?? "[]");
    return Array.isArray(value) ? (value as string[]) : [];
  } catch {
    return [];
  }
}

/**
 * A collapsible pane (data-toggle in the mockups): toggles a class such as "side-collapsed" on <body>
 * and remembers the choice on this device.
 */
export function useCollapsed(cls: string, key: string, startCollapsed?: () => boolean): [boolean, () => void] {
  const storageKey = `cradle-panes:${key}`;
  // Nothing saved yet on this device: startCollapsed decides (the chat panel starts closed below 1240px).
  const [collapsed, setCollapsed] = useState(() => {
    let stored: string | null = null;
    try {
      stored = localStorage.getItem(storageKey);
    } catch {
      stored = null;
    }
    if (stored === null && startCollapsed) return startCollapsed();
    return savedPanes(storageKey).includes(cls);
  });
  // Before the first paint, so a remembered collapsed rail does not open wide and animate shut.
  useLayoutEffect(() => {
    document.body.classList.toggle(cls, collapsed);
    // Other panes of the same app share this key: change only this one.
    const others = savedPanes(storageKey).filter((c) => c !== cls);
    try {
      localStorage.setItem(storageKey, JSON.stringify(collapsed ? [...others, cls] : others));
    } catch {
      // Private mode: remembered for this page only.
    }
    return () => document.body.classList.remove(cls);
  }, [cls, collapsed, storageKey]);
  return [collapsed, () => setCollapsed((c) => !c)];
}

/**
 * <span data-page data-hl data-tone> in the mockups: the decorative page drawing from ui.js page(), built as
 * React nodes. hl marks the highlighted band (0 to 7); tone is the header colour, from a fixed palette.
 */
export function PageSvg({ hl, tone }: { hl?: number; tone?: string }) {
  const bands = [];
  let y = 30;
  for (let i = 0; i < 8; i++) {
    const isHl = i === hl;
    if (i === 2 || i === 5) {
      bands.push(<rect key={`h${i}`} x="10" y={y} width="34" height="3" rx="1.5" fill="#1B1D17" opacity=".55" />);
      y += 7;
    }
    if (isHl) bands.push(<rect key={`m${i}`} x="7" y={y - 2.5} width="66" height="13" rx="3" fill="var(--olive-100)" />);
    const opacity = isHl ? ".5" : ".16";
    bands.push(<rect key={`a${i}`} x="10" y={y} width="60" height="2.4" rx="1.2" fill="#1B1D17" opacity={opacity} />);
    bands.push(
      <rect key={`b${i}`} x="10" y={y + 5} width={38 + ((i * 7) % 20)} height="2.4" rx="1.2" fill="#1B1D17" opacity={opacity} />,
    );
    y += 13;
  }
  return (
    <svg className="page-svg" viewBox="0 0 80 132" preserveAspectRatio="xMidYMin slice" aria-hidden="true">
      <rect width="80" height="132" fill="#fff" />
      <rect width="80" height="20" fill={tone || "var(--olive-700)"} />
      <rect x="10" y="7" width="30" height="3" rx="1.5" fill="#fff" opacity=".9" />
      <rect x="10" y="12.5" width="18" height="2" rx="1" fill="#fff" opacity=".6" />
      {bands}
    </svg>
  );
}
