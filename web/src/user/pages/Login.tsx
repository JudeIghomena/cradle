// Sign in and create account. Exact port of design/mockups/login.html (approved 2026-12-12),
// including the approved sign in result states.
import { useEffect, useRef, useState } from "react";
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

type Mode = "in" | "up";

const NOTE = {
  in: "We only read your name and email from Google.",
  up: "Your account is created the first time you continue. We only read your name and email.",
};

export function Login() {
  useBodyClass("page-login");
  const result = useSignInResult();
  const [mode, setMode] = useState<Mode>("in");
  const segRef = useRef<HTMLDivElement>(null);
  const thumbRef = useRef<HTMLSpanElement>(null);
  const stageRef = useRef<HTMLDivElement>(null);

  // Segmented control: slide the thumb under the pressed button (same maths as the mockup).
  useEffect(() => {
    const place = () => {
      const button = segRef.current?.querySelector<HTMLButtonElement>(`button[data-mode="${mode}"]`);
      const thumb = thumbRef.current;
      if (!button || !thumb) return;
      thumb.style.width = `${button.offsetWidth}px`;
      thumb.style.transform = `translateX(${button.offsetLeft - 3}px)`;
    };
    const frame = requestAnimationFrame(place);
    // Measure again once the web font is in: the fallback font is wider, so a first frame
    // measurement can leave the thumb a few pixels wider than its button.
    let live = true;
    void document.fonts?.ready.then(() => live && place()); // jsdom has no FontFaceSet
    window.addEventListener("resize", place);
    return () => {
      live = false;
      cancelAnimationFrame(frame);
      window.removeEventListener("resize", place);
    };
  }, [mode]);

  // The panda watches the pointer: motion that answers what the person does.
  useEffect(() => {
    const onMove = (e: PointerEvent) => {
      const stage = stageRef.current;
      const pupils = stage?.querySelector<SVGGElement>(".hero-panda .pupils");
      if (!pupils || !stage || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
      const r = stage.getBoundingClientRect();
      const dx = Math.max(-1, Math.min(1, (e.clientX - (r.left + r.width / 2)) / 400));
      const dy = Math.max(-1, Math.min(1, (e.clientY - (r.top + r.height / 2)) / 400));
      pupils.style.transform = `translate(${(dx * 1.4).toFixed(2)}px,${(dy * 1.2).toFixed(2)}px)`;
    };
    window.addEventListener("pointermove", onMove);
    return () => window.removeEventListener("pointermove", onMove);
  }, []);

  return (
    <>
      <ThemeSwitch />
      <main className="card shell">
        <section className="art" aria-hidden="true">
          <div className="aurora a1"></div>
          <div className="aurora a2"></div>
          <div className="aurora a3"></div>
          <div className="stage pop" ref={stageRef}>
            <div className="halo"></div>
            <Panda className="hero-panda" mood={result ? "unsure" : "idle"} size={190} />
          </div>
          <div className="float material f1">
            <Icon name="file-text" size={16} />
            <div>
              Glucophage label<small>38 pages, ready</small>
            </div>
          </div>
          <div className="float material f2">
            <span className="cite" style={{ margin: 0 }}>
              2.1
            </span>
            <div>
              Adult dosage<small>Page 3</small>
            </div>
          </div>
          <div className="float material f3">
            <Icon name="shield-check" size={16} />
            <div>Every answer cited</div>
          </div>
          <div className="float material f4">
            <Icon name="search-x" size={16} />
            <div>Says so when it doesn't know</div>
          </div>
        </section>

        <section className="form">
          <div className="brand rise d1">
            <Panda mood="idle" size={30} />
            Cradle
          </div>

          <div className="segmented rise d2" role="group" aria-label="Sign in or create an account" ref={segRef}>
            <span className="thumb" ref={thumbRef}></span>
            <button type="button" aria-pressed={mode === "in"} data-mode="in" onClick={() => setMode("in")}>
              Sign in
            </button>
            <button type="button" aria-pressed={mode === "up"} data-mode="up" onClick={() => setMode("up")}>
              Create account
            </button>
          </div>

          <div className="swap rise d3">
            <div data-for="in" hidden={mode !== "in"}>
              <h1 className="h1">Welcome back</h1>
              <p className="body">Pick up where you left off. Your documents and questions are waiting.</p>
            </div>
            <div data-for="up" hidden={mode !== "up"}>
              <h1 className="h1">Answers you can check</h1>
              <p className="body">
                Ask questions about drug labels and your own documents. Every answer cites the exact section and page.
              </p>
            </div>
          </div>

          <div className="notices">
            <SignInNotice
              code="refused"
              tone="risk"
              icon="ban"
              title="This Google account can't sign in"
              text="Cradle may be invite only right now, or this account may be turned off. Try another Google account, or ask your Cradle contact for an invite."
              shown={result === "refused"}
            />
            <SignInNotice
              code="try_again"
              tone="warn"
              icon="refresh-cw"
              title="Sign in didn't finish"
              text="The page was open too long or the sign in was interrupted. Continue with Google to start again."
              shown={result === "try_again"}
            />
          </div>

          <div className="actions rise d4">
            <a className="btn btn-google" href={GOOGLE_START}>
              <GoogleMark />
              Continue with Google
            </a>
            <p className="note">
              <Icon name="lock" size={14} />
              <span data-note="">{NOTE[mode]}</span>
            </p>
          </div>

          <ul className="points rise d5">
            <li>
              <span className="ic">
                <Icon name="book-open" size={16} />
              </span>
              Answers come only from your documents
            </li>
            <li>
              <span className="ic">
                <Icon name="shield-check" size={16} />
              </span>
              Every claim links to its source passage
            </li>
            <li>
              <span className="ic">
                <Icon name="search-x" size={16} />
              </span>
              Cradle tells you when the documents don't cover it
            </li>
          </ul>
          <p className="fine">
            By continuing you agree to the Terms and Privacy Policy. Cradle helps you read documents; it is not medical
            advice.
          </p>
        </section>
      </main>
    </>
  );
}
