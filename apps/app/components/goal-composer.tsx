"use client";

import { Loader2, Paperclip, X, ArrowUp, Square } from "lucide-react";
import {
  type ChangeEvent,
  type Dispatch,
  type SetStateAction,
  memo,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";

import { cn } from "@/lib/utils";

/** The goal composer — §5 step 1: one large conversational prompt.
 *
 * Adapted from a light-mode shadcn chat input. Three things changed on the way
 * in, and the reasons matter more than the diff:
 *
 * 1. **Colours are theme tokens, not greys.** The original hardcoded `bg-white`
 *    / `text-black` / `bg-gray-100`. This app is near-black with a single pink
 *    accent, so a literal paste renders a white slab glued onto a dark page.
 *
 * 2. **Attachments are staged, never faked.** The original shipped a mock
 *    uploader that called `URL.createObjectURL` behind a fake delay and reported
 *    success. In a product whose promise is *"where every number came from"*,
 *    showing a file as attached when nothing was ingested is the worst possible
 *    lie. Files here are held in memory and clearly labelled as not-yet-evidence
 *    until the agent exists and the server has actually ingested them — which is
 *    also the only order that works, since ingestion needs an agent id.
 *
 * 3. **Suggestions are the real trading templates**, not the stock filler about
 *    time management. They double as §5's worked example.
 *
 * The original's framer-motion `AnimatePresence` was dropped after browser
 * testing: on exit it animated to `opacity: 0` but never unmounted, leaving
 * invisible buttons occupying 66px of layout and still in the tab order. A CSS
 * keyframe does the same job, has no exit path to get stuck in, and gave the
 * page back ~46 kB against §19's one-second shell target.
 */

export interface StagedFile {
  /** Object URL, for preview only. Revoked on removal and on send. */
  url: string;
  name: string;
  contentType: string;
  size: number;
  file: File;
}

const MAX_FILE_BYTES = 2 * 1024 * 1024; // Matches the server's own upload cap.

const SUGGESTIONS = [
  {
    title: "Track smart money",
    label: "Follow proven wallets with market confirmation",
    goal:
      "Follow consistently profitable ETH wallets on Hyperliquid and Lighter. Confirm entries with funding and open interest. Avoid buying after large moves. Never risk more than 2% per trade.",
  },
  {
    title: "Fade crowded trades",
    label: "Position against overheated consensus",
    goal:
      "When funding is unusually expensive and tracked wallets are heavily positioned the same way, stand aside or take the other side. Cap leverage at 2x and stop out at 5%.",
  },
  {
    title: "Trade momentum",
    label: "Follow strength while filtering expensive funding",
    goal:
      "Trade BTC and ETH trend changes confirmed by rising open interest, but skip entries when funding is already expensive. Long only, 3% per trade, 15% maximum drawdown.",
  },
  {
    title: "Buy capitulation",
    label: "Enter after sharp, exhausted sell-offs",
    goal:
      "After a sharp liquidation-driven drop in ETH, look for stabilisation in open interest before entering long. Skip if funding is still deeply negative. 2% per trade, 10% maximum drawdown.",
  },
];

function SuggestionGrid({ onPick }: { onPick: (goal: string) => void }) {
  return (
    <div className="grid w-full gap-2 pb-2 sm:grid-cols-2">
      {SUGGESTIONS.map((suggestion, index) => (
        <div
          key={suggestion.title}
          style={{ animationDelay: `${index * 40}ms` }}
          className={cn("animate-fade-up h-full", index > 1 ? "hidden sm:block" : "block")}
        >
          <button
            type="button"
            onClick={() => onPick(suggestion.goal)}
            className="group flex h-full w-full flex-col items-start justify-start gap-1.5 rounded-xl border border-edge bg-card px-4 py-3.5 text-left text-sm transition-colors hover:border-accent/40 hover:bg-accent/[0.04] focus-visible:border-accent/60 focus-visible:outline-none"
          >
            <span className="font-medium text-ink transition-colors group-hover:text-accent">
              {suggestion.title}
            </span>
            <span className="text-xs leading-relaxed text-muted">{suggestion.label}</span>
          </button>
        </div>
      ))}
    </div>
  );
}

function StagedFileChip({
  staged,
  onRemove,
}: {
  staged: StagedFile;
  onRemove: () => void;
}) {
  const isImage = staged.contentType.startsWith("image/");
  return (
    <div className="group relative shrink-0">
      <div className="flex h-16 w-20 flex-col items-center justify-center overflow-hidden rounded-md border border-edge bg-card">
        {isImage ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img
            src={staged.url}
            alt={staged.name}
            className="size-full object-cover"
          />
        ) : (
          <span className="p-1 text-center text-[10px] text-muted">
            {staged.name.split(".").pop()?.toUpperCase() || "FILE"}
          </span>
        )}
      </div>
      <div className="mt-1 max-w-20 truncate text-[10px] text-muted">{staged.name}</div>
      <button
        type="button"
        onClick={onRemove}
        aria-label={`Remove ${staged.name}`}
        className="absolute -right-1.5 -top-1.5 z-20 flex size-5 items-center justify-center rounded-full border border-edge bg-panel text-muted opacity-0 transition-opacity hover:text-ink group-hover:opacity-100"
      >
        <X className="size-3" />
      </button>
    </div>
  );
}

interface GoalComposerProps {
  onSubmit: (params: { goal: string; files: StagedFile[] }) => void;
  onStop?: () => void;
  busy?: boolean;
  disabled?: boolean;
  /** Hides the suggestion grid once the user is past first contact. */
  showSuggestions?: boolean;
  placeholder?: string;
  initialGoal?: string;
  className?: string;
  files: StagedFile[];
  setFiles: Dispatch<SetStateAction<StagedFile[]>>;
}

function PureGoalComposer({
  onSubmit,
  onStop,
  busy = false,
  disabled = false,
  showSuggestions = true,
  placeholder = "Describe how you want your agent to trade…",
  initialGoal = "",
  className,
  files,
  setFiles,
}: GoalComposerProps) {
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [goal, setGoal] = useState(initialGoal);
  const [notice, setNotice] = useState("");

  const adjustHeight = useCallback(() => {
    const textarea = textareaRef.current;
    if (!textarea) return;
    textarea.style.height = "auto";
    textarea.style.height = `${textarea.scrollHeight + 2}px`;
  }, []);

  useEffect(() => {
    adjustHeight();
  }, [goal, adjustHeight]);

  useEffect(() => {
    if (initialGoal) setGoal(initialGoal);
  }, [initialGoal]);

  const handleFileChange = useCallback(
    (event: ChangeEvent<HTMLInputElement>) => {
      const picked = Array.from(event.target.files || []);
      if (fileInputRef.current) fileInputRef.current.value = "";
      if (picked.length === 0) return;

      const tooBig = picked.filter((f) => f.size > MAX_FILE_BYTES);
      const usable = picked.filter((f) => f.size <= MAX_FILE_BYTES);

      setNotice(
        tooBig.length > 0
          ? `${tooBig.length} file(s) skipped — the limit is 2 MB each.`
          : "",
      );

      setFiles((current) => [
        ...current,
        ...usable.map((file) => ({
          url: URL.createObjectURL(file),
          name: file.name,
          contentType: file.type || "application/octet-stream",
          size: file.size,
          file,
        })),
      ]);
    },
    [setFiles],
  );

  const removeFile = useCallback(
    (target: StagedFile) => {
      URL.revokeObjectURL(target.url);
      setFiles((current) => current.filter((f) => f.url !== target.url));
      textareaRef.current?.focus();
    },
    [setFiles],
  );

  const canSubmit = !busy && !disabled && goal.trim().length > 0;

  const submit = useCallback(() => {
    if (!canSubmit) return;
    onSubmit({ goal: goal.trim(), files });
  }, [canSubmit, goal, files, onSubmit]);

  return (
    <div className={cn("relative flex w-full flex-col gap-4", className)}>
      {showSuggestions && goal.trim().length === 0 && files.length === 0 && (
        <SuggestionGrid
          onPick={(picked) => {
            setGoal(picked);
            requestAnimationFrame(() => {
              adjustHeight();
              textareaRef.current?.focus();
            });
          }}
        />
      )}

      <input
        type="file"
        ref={fileInputRef}
        multiple
        tabIndex={-1}
        onChange={handleFileChange}
        disabled={busy || disabled}
        accept=".csv,.json,.pdf,.txt,.md,image/*"
        className="pointer-events-none fixed -left-4 -top-4 size-0.5 opacity-0"
      />

      {files.length > 0 && (
        <div className="flex flex-row items-end gap-3 overflow-x-auto pb-1 pl-1 pt-2">
          {files.map((staged) => (
            <StagedFileChip
              key={staged.url}
              staged={staged}
              onRemove={() => removeFile(staged)}
            />
          ))}
        </div>
      )}

      <div className="relative">
        <textarea
          ref={textareaRef}
          value={goal}
          rows={1}
          autoFocus
          // Only `busy` disables the field, never `disabled`. Someone without a
          // wallet connected should still be able to draft a goal and explore
          // the suggestions — gating happens at submit, where the reason can
          // actually be explained. A dead input explains nothing.
          disabled={busy}
          placeholder={placeholder}
          onChange={(e) => setGoal(e.target.value)}
          onKeyDown={(event) => {
            if (
              event.key === "Enter" &&
              !event.shiftKey &&
              !event.nativeEvent.isComposing
            ) {
              event.preventDefault();
              submit();
            }
          }}
          className="max-h-[50vh] min-h-[96px] w-full resize-none overflow-y-auto rounded-2xl border border-edge bg-card p-4 pb-14 text-sm leading-relaxed text-ink placeholder:text-muted focus:border-accent/50 focus:outline-none disabled:opacity-60"
        />

        <div className="absolute bottom-0 left-0 z-10 flex w-fit p-3">
          <button
            type="button"
            onClick={() => fileInputRef.current?.click()}
            disabled={busy}
            aria-label="Attach files"
            className="flex size-8 items-center justify-center rounded-md border border-edge text-muted transition-colors hover:text-ink disabled:opacity-40"
          >
            <Paperclip className="size-3.5 -rotate-45" />
          </button>
        </div>

        <div className="absolute bottom-0 right-0 z-10 flex w-fit items-center gap-2 p-3">
          <span className="hidden text-[10px] text-muted sm:inline">
            Enter to send · Shift+Enter for a new line
          </span>
          {busy && onStop ? (
            <button
              type="button"
              onClick={onStop}
              aria-label="Stop"
              className="flex size-8 items-center justify-center rounded-full border border-edge bg-panel text-ink transition-colors hover:border-accent/40"
            >
              <Square className="size-3 fill-current" />
            </button>
          ) : (
            <button
              type="button"
              onClick={submit}
              disabled={!canSubmit}
              aria-label="Create agent"
              className="flex size-8 items-center justify-center rounded-full border border-accent/50 bg-accent/15 text-ink transition-colors hover:bg-accent/25 disabled:cursor-not-allowed disabled:opacity-40"
            >
              {busy ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <ArrowUp className="size-3.5" />
              )}
            </button>
          )}
        </div>
      </div>

      {notice && <p className="text-xs text-amber-400">{notice}</p>}

      {files.length > 0 && (
        // Stated plainly: a staged file is not evidence yet. The agent has to
        // exist before the server can ingest it, hash it, and record where it
        // came from — and until that happens it has contributed nothing.
        <p className="text-xs text-muted">
          {files.length} file{files.length === 1 ? "" : "s"} staged. They are uploaded
          and hashed after the agent is created — nothing is ingested until then.
        </p>
      )}
    </div>
  );
}

export const GoalComposer = memo(PureGoalComposer);
