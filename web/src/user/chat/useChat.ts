// One conversation's turns and the answer being streamed. Lives above the route switch, so moving from
// "/" to "/c/<id>" on the first stage event never remounts or restarts the stream.
import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { applyEvent, postChat } from "./stream";
import type { CheckState, Turn } from "./types";

type Options = {
  /** The conversation id from the first stage event of a new chat. */
  onConversation?: (id: string) => void;
  /** After every question ends, however it ends (to refresh the questions left). */
  onSettled?: () => void;
};

export type Chat = {
  turns: Turn[];
  conversationId: string | null;
  running: boolean;
  ask: (question: string, documentIds?: string[]) => void;
  retry: (turnId: number) => void;
  stop: () => void;
  /** Empties the thread for another conversation (or none), stopping any answer. */
  reset: (conversationId: string | null) => void;
  /** Shows a saved conversation's turns, if it is still the current one and nothing was asked meanwhile. */
  load: (conversationId: string, turns: Omit<Turn, "id">[]) => void;
  /** Sets the External check shown under one answer. */
  setCheck: (turnId: number, check: CheckState) => void;
};

let nextId = 1;

export function useChat({ onConversation, onSettled }: Options = {}): Chat {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const controller = useRef<AbortController | null>(null);
  const conversation = useRef<string | null>(null);
  const latest = useRef<Turn[]>(turns);
  const callbacks = useRef({ onConversation, onSettled });
  useLayoutEffect(() => {
    latest.current = turns;
    callbacks.current = { onConversation, onSettled };
  });

  const run = useCallback((id: number, question: string, documentIds?: string[]) => {
    const update = (change: (turn: Turn) => Turn) => setTurns((all) => all.map((t) => (t.id === id ? change(t) : t)));
    controller.current?.abort();
    const abort = new AbortController();
    controller.current = abort;
    setRunning(true);
    const asked = conversation.current;
    void postChat({ question, conversationId: asked, documentIds }, abort.signal, (event) => {
      if (abort.signal.aborted) return;
      const cid = event.data.conversation_id;
      if (event.event === "stage" && typeof cid === "string" && conversation.current === null) {
        conversation.current = cid;
        setConversationId(cid);
        callbacks.current.onConversation?.(cid);
      }
      update((turn) => applyEvent(turn, event));
    })
      .then((error) => {
        if (abort.signal.aborted) return;
        update((turn) => (error && turn.status === "running" ? { ...turn, status: "error", error } : turn));
      })
      .catch(() => {
        // Stopped: keep what was shown.
        update((turn) => (turn.status === "running" ? { ...turn, status: "stopped" } : turn));
      })
      .finally(() => {
        if (controller.current === abort) {
          controller.current = null;
          setRunning(false);
        }
        callbacks.current.onSettled?.();
      });
  }, []);

  const ask = useCallback(
    (question: string, documentIds?: string[]) => {
      const text = question.trim();
      if (!text || controller.current) return;
      const id = nextId++;
      setTurns((all) => [...all, blank(id, text, documentIds)]);
      run(id, text, documentIds);
    },
    [run],
  );

  const retry = useCallback(
    (turnId: number) => {
      const turn = latest.current.find((t) => t.id === turnId);
      if (controller.current || !turn) return;
      setTurns((all) => all.map((t) => (t.id === turnId ? blank(turnId, t.question, t.documentIds) : t)));
      run(turnId, turn.question, turn.documentIds);
    },
    [run],
  );

  const stop = useCallback(() => controller.current?.abort(), []);

  const reset = useCallback((id: string | null) => {
    controller.current?.abort();
    controller.current = null;
    conversation.current = id;
    setConversationId(id);
    setTurns([]);
    setRunning(false);
  }, []);

  const load = useCallback((id: string, saved: Omit<Turn, "id">[]) => {
    if (conversation.current !== id || controller.current || latest.current.length) return;
    const next = saved.map((turn) => ({ ...turn, id: nextId++ }));
    latest.current = next;
    setTurns(next);
  }, []);

  const setCheck = useCallback((turnId: number, check: CheckState) => {
    setTurns((all) => all.map((t) => (t.id === turnId ? { ...t, externalCheck: check } : t)));
  }, []);

  return { turns, conversationId, running, ask, retry, stop, reset, load, setCheck };
}

function blank(id: number, question: string, documentIds?: string[]): Turn {
  return { id, question, documentIds, status: "running", stage: "sending", text: "", passages: [], steps: [], cited: [] };
}
