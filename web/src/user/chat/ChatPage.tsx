// The chat page (design/mockups/chat.html): thread, composer and the "How Cradle answered" panel.
import { useRef, useState } from "react";
import type { Me } from "../../shared/session";
import { useCollapsed } from "../../shared/ui/primitives";
import { Shell } from "../Shell";
import { Composer } from "./Composer";
import { runExternalCheck } from "./external";
import { type CheckControls, type Selected, TurnView, useStickToEnd } from "./Thread";
import type { Doc } from "./types";
import type { Chat } from "./useChat";
import { WorkPanel } from "./WorkPanel";

type Props = {
  me: Me;
  docs: readonly Doc[];
  docsLoaded?: boolean;
  left: number | null;
  chat: Chat;
  /** A saved conversation is still loading: asking now would hide its history, so sending waits. */
  loading?: boolean;
};

// Below desktop width the panel is a sheet: it starts closed until the person opens it on this device.
const narrow = () => typeof window.matchMedia === "function" && window.matchMedia("(max-width: 1240px)").matches;

export function ChatPage({ me, docs, docsLoaded = true, left, chat, loading = false }: Props) {
  const [collapsed, toggle] = useCollapsed("work-collapsed", "chat", narrow);
  const [picked, setPicked] = useState<Selected>(null);
  const thread = useStickToEnd();
  const { turns } = chat;

  // External check: today's count follows /api/me, and each result's own count once it arrives.
  const fromMe = me.external_check ?? null;
  const [usage, setUsage] = useState(fromMe);
  const [seenMe, setSeenMe] = useState(fromMe);
  if (seenMe !== fromMe) {
    setSeenMe(fromMe);
    setUsage(fromMe);
  }
  // The result shown in the work panel, until the person picks a passage or asks again.
  const [focusedCheck, setFocusedCheck] = useState<number | null>(null);
  const inFlight = useRef(new Set<number>());
  const runCheck = (turnId: number) => {
    const turn = turns.find((t) => t.id === turnId);
    if (!turn?.messageId || inFlight.current.has(turnId)) return;
    inFlight.current.add(turnId);
    chat.setCheck(turnId, { status: "checking" });
    void runExternalCheck(turn.messageId).then((reply) => {
      inFlight.current.delete(turnId);
      chat.setCheck(turnId, reply.state);
      if (reply.state.status === "limit") setUsage((u) => (u ? { ...u, used: Math.max(u.used, u.limit) } : u));
      if (reply.used !== undefined && reply.limit !== undefined) {
        const { used, limit } = reply;
        setUsage((u) => (u ? { ...u, used, limit } : u));
      }
      if (reply.state.status === "done") {
        setFocusedCheck(turnId);
        if (collapsed) toggle();
      }
    });
  };
  const check: CheckControls = {
    enabled: usage?.enabled === true,
    used: usage?.used ?? 0,
    limit: usage?.limit ?? 0,
    onCheck: runCheck,
    onFocus: (turnId) => setFocusedCheck(turnId),
  };
  const focused = focusedCheck !== null ? turns.find((t) => t.id === focusedCheck) : undefined;
  const checkPanel =
    focused?.externalCheck?.status === "done" ? { result: focused.externalCheck.result, used: check.used, limit: check.limit } : null;

  // The selection follows the newest answer until the person picks a passage of an earlier one.
  const latestAnswered = [...turns].reverse().find((t) => t.status === "answered" && t.cited.length);
  const pickedTurn = picked ? turns.find((t) => t.id === picked.turnId && t.status === "answered") : undefined;
  const selected: Selected = pickedTurn ? picked : latestAnswered ? { turnId: latestAnswered.id, n: latestAnswered.cited[0]! } : null;
  const last = turns[turns.length - 1] ?? null;
  // The panel shows the turn being answered, else the one whose passage is selected.
  const panelTurn = last && last.status === "running" ? last : (turns.find((t) => t.id === selected?.turnId) ?? last);

  const select = (turnId: number, n: number) => {
    setPicked({ turnId, n });
    setFocusedCheck(null);
    if (collapsed) toggle();
  };
  const ask = (question: string, documentIds?: string[]) => {
    setPicked(null);
    setFocusedCheck(null);
    chat.ask(question, documentIds);
  };
  const ready = docs.filter((d) => d.status === "ready").length;
  const title = turns[0]?.question ?? "Conversation";

  return (
    <Shell
      me={me}
      docs={docs}
      left={left}
      title={title}
      page="chat"
      chip={docsLoaded ? ready : undefined}
      work={{
        collapsed,
        toggle,
        panel: (
          <WorkPanel
            turn={panelTurn}
            docs={docs}
            selected={panelTurn && selected?.turnId === panelTurn.id ? selected.n : null}
            onSelect={(n) => panelTurn && setPicked({ turnId: panelTurn.id, n })}
            onHide={toggle}
            collapsed={collapsed}
            check={chat.running ? null : checkPanel}
          />
        ),
      }}
    >
      <div className="thread" ref={thread}>
        {turns.map((turn) => (
          <TurnView
            key={turn.id}
            turn={turn}
            docs={docs}
            selected={selected}
            onSelect={select}
            onAsk={ask}
            busy={chat.running || loading}
            onRetry={chat.retry}
            onFollowUp={() => document.getElementById("q")?.focus()}
            check={check}
          />
        ))}
      </div>
      <div className="composer">
        <Composer rows={1} running={chat.running} disabled={loading} onAsk={ask} onStop={chat.stop} />
        <p className="disclaimer">Cradle answers only from your documents and shows its sources. It is not medical advice.</p>
      </div>
    </Shell>
  );
}
