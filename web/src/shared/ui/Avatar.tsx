// The avatar circle of the mockups (.avatar). Shows the person's saved profile photo when the API gives an
// avatar_url, and the initials when there is none or the image fails to load. The image fills the circle;
// that sizing is the only addition to the approved .avatar rule (Jude, 2026-12-13: photos replace initials).
import { type CSSProperties, type ReactNode, useState } from "react";

const IMAGE: CSSProperties = { width: "100%", height: "100%", borderRadius: "50%", objectFit: "cover", display: "block" };

/** Only our own relative avatar routes are ever loaded (app host and netops), never a URL from elsewhere. */
export function safeAvatarUrl(url: unknown): string | null {
  return typeof url === "string" && /^\/api\/(admin\/)?avatars\//.test(url) ? url : null;
}

type Props = { url?: string | null; initials: ReactNode; style?: CSSProperties; className?: string };

function Photo({ src, initials }: { src: string; initials: ReactNode }) {
  const [failed, setFailed] = useState(false);
  return failed ? <>{initials}</> : <img src={src} alt="" style={IMAGE} onError={() => setFailed(true)} />;
}

export function Avatar({ url, initials, style, className = "avatar" }: Props) {
  const src = safeAvatarUrl(url);
  return (
    <span className={className} style={style}>
      {/* Keyed by the address, so a new person or a new photo gets a fresh try after an earlier failure. */}
      {src ? <Photo key={src} src={src} initials={initials} /> : initials}
    </span>
  );
}
