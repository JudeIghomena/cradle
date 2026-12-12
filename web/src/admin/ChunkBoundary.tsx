// If a lazy netops chunk fails to load (a deploy between page load and import, or a dropped connection),
// show the server error page instead of a blank screen. Without the chunk netops.css is missing, so the
// card shows in the shared styles; "Try again" reloads and fetches the current chunks.
import { Component, type ReactNode } from "react";
import { ServerError } from "../shared/ui/States";

export class ChunkBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    return this.state.failed ? <ServerError title="Cradle could not load, netops" /> : this.props.children;
  }
}
