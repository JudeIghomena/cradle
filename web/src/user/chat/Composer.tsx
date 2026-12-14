// The ask card (form.card.ask) from new.html and chat.html. Enter sends, Shift Enter adds a line, the field
// grows to six lines. While an answer streams the send button becomes the design system's Stop button.
import { type ReactNode, useRef, useState } from "react";
import { Icon } from "../../shared/ui/primitives";

type Props = {
  rows: number;
  running?: boolean;
  onAsk: (question: string) => void;
  onStop?: () => void;
  /** Between the paperclip and the send button (the documents chip on New question). */
  extra?: ReactNode;
  /** The send button is disabled while the field is empty (as on new.html). */
  disableEmpty?: boolean;
  /** Nothing can be sent yet (a saved conversation is still loading). */
  disabled?: boolean;
};

const MAX_LINES = 6;

function grow(el: HTMLTextAreaElement) {
  el.style.height = "auto";
  const line = parseFloat(getComputedStyle(el).lineHeight) || 24;
  el.style.height = `${Math.min(el.scrollHeight, line * MAX_LINES)}px`;
}

export function Composer({ rows, running = false, onAsk, onStop, extra, disableEmpty = false, disabled = false }: Props) {
  const [value, setValue] = useState("");
  const field = useRef<HTMLTextAreaElement>(null);
  const send = () => {
    if (running || disabled || !value.trim()) return;
    onAsk(value.trim());
    setValue("");
    if (field.current) field.current.style.height = "";
  };
  return (
    <form
      className="card ask"
      onSubmit={(event) => {
        event.preventDefault();
        send();
      }}
    >
      <label className="sr-only" htmlFor="q">
        Your question
      </label>
      <textarea
        id="q"
        ref={field}
        rows={rows}
        placeholder="Ask about your documents"
        value={value}
        maxLength={2000}
        onChange={(event) => {
          setValue(event.target.value);
          grow(event.target);
        }}
        onKeyDown={(event) => {
          if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault();
            send();
          }
        }}
      />
      <div className="row">
        <button className="btn btn-ghost btn-icon btn-sm" type="button" aria-label="Add a document">
          <Icon name="paperclip" size={18} />
        </button>
        {extra}
        {running ? (
          <button className="btn btn-primary btn-icon btn-sm send" type="button" aria-label="Stop" onClick={onStop}>
            <span className="spinner"></span>
          </button>
        ) : (
          <button
            className="btn btn-primary btn-icon btn-sm send"
            type="submit"
            aria-label="Ask"
            disabled={disabled || (disableEmpty && !value.trim())}
          >
            <Icon name="arrow-up" size={18} />
          </button>
        )}
      </div>
    </form>
  );
}
