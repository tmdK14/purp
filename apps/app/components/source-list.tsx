"use client";

import { FormEvent, useState } from "react";

import type { AgentSource } from "@/lib/types";

const FRESHNESS_TONE: Record<string, string> = {
  fresh: "text-emerald-400",
  aging: "text-amber-400",
  stale: "text-rose-400",
  unknown: "text-muted",
};

const TYPE_ICON: Record<string, string> = {
  text: "✎", csv: "▤", json: "{}", url: "↗", pdf: "▤",
  document: "▤", wallet: "◈", market: "◎", news: "◇", agent: "◆",
};

/** Chronological source stream: what was used, where it came from, how old it is.
 *
 * Every row shows retrieval time and a direct link where one exists, because a
 * claim the user cannot open and check is not evidence.
 */
function SourceList({
  sources, onAdd, onUpload, onDelete, busy,
}: {
  sources: AgentSource[];
  onAdd: (type: string, value: string, title: string) => Promise<void>;
  onUpload: (file: File) => Promise<void>;
  onDelete: (id: number) => void;
  busy: boolean;
}) {
  const [type, setType] = useState("url");
  const [value, setValue] = useState("");
  const [error, setError] = useState("");

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!value.trim() || busy) return;
    setError("");
    try {
      await onAdd(type, value.trim(), "");
      setValue("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not add that source.");
    }
  }

  return (
    <div className="space-y-3">
      <form onSubmit={submit} className="space-y-2 rounded-lg border border-edge bg-card p-3">
        <div className="flex gap-1">
          {["url", "text", "wallet", "market", "csv", "json"].map((option) => (
            <button
              key={option}
              type="button"
              onClick={() => setType(option)}
              className={`rounded border px-2 py-1 text-[11px] transition-colors ${
                type === option
                  ? "border-accent/50 bg-accent/10 text-ink"
                  : "border-edge bg-panel text-muted hover:text-ink"
              }`}
            >
              {option}
            </button>
          ))}
        </div>
        <textarea
          value={value}
          onChange={(e) => setValue(e.target.value)}
          rows={type === "text" || type === "csv" || type === "json" ? 3 : 1}
          placeholder={
            type === "url" ? "https://…"
              : type === "wallet" ? "0x…"
                : type === "market" ? "ETH"
                  : "Paste content"
          }
          className="w-full resize-none rounded-md border border-edge bg-panel p-2 text-xs text-ink placeholder:text-muted focus:border-accent/50 focus:outline-none"
        />
        <button
          type="submit"
          disabled={busy || !value.trim()}
          className="w-full rounded-md border border-edge bg-panel px-2 py-1.5 text-xs text-ink transition-colors hover:border-accent/50 disabled:opacity-40"
        >
          {busy ? "Adding…" : "Attach source"}
        </button>
        <label className="block cursor-pointer rounded-md border border-dashed border-edge px-2 py-1.5 text-center text-[11px] text-muted transition-colors hover:border-accent/50 hover:text-ink">
          {busy ? "Uploading…" : "or upload a file (CSV, JSON, PDF, text)"}
          <input
            type="file"
            className="hidden"
            accept=".csv,.json,.pdf,.txt,.md,text/csv,application/json,application/pdf,text/plain"
            disabled={busy}
            onChange={async (event) => {
              const file = event.target.files?.[0];
              if (!file) return;
              setError("");
              try {
                await onUpload(file);
              } catch (err) {
                setError(err instanceof Error ? err.message : "Could not upload that file.");
              } finally {
                // Reset so re-selecting the same file fires change again.
                event.target.value = "";
              }
            }}
          />
        </label>
        {error && <p className="text-[11px] text-rose-400">{error}</p>}
      </form>

      {sources.length === 0 ? (
        <p className="px-1 text-xs text-muted">
          No sources attached. Links, notes, wallets and markets all become dated,
          hashed evidence.
        </p>
      ) : (
        <ul className="space-y-2">
          {sources.map((source) => (
            <li key={source.id} className="rounded-lg border border-edge bg-card p-2.5">
              <div className="flex items-start gap-2">
                <span aria-hidden className="mt-0.5 text-xs text-muted">
                  {TYPE_ICON[source.source_type] ?? "•"}
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex items-baseline gap-2">
                    <p className="min-w-0 flex-1 truncate text-xs font-medium text-ink" title={source.title}>
                      {source.title || source.source_type}
                    </p>
                    <span className={`shrink-0 text-[10px] ${FRESHNESS_TONE[source.freshness_status]}`}>
                      {source.freshness_status}
                    </span>
                  </div>
                  <p className="mt-0.5 text-[10px] text-muted">
                    {source.provider && `${source.provider} · `}
                    retrieved {new Date(source.retrieved_at).toLocaleString()}
                  </p>
                  {source.parse_status !== "ok" && (
                    <p className="mt-0.5 text-[10px] text-amber-400">
                      {source.parse_status}
                      {source.parse_error ? `: ${source.parse_error}` : ""}
                    </p>
                  )}
                  {source.excerpt && (
                    <p className="mt-1 line-clamp-2 text-[11px] leading-snug text-muted">
                      {source.excerpt}
                    </p>
                  )}
                  <div className="mt-1 flex items-center gap-2">
                    {source.canonical_url && (
                      <a
                        href={source.canonical_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="text-[10px] text-accent hover:underline"
                      >
                        Open source ↗
                      </a>
                    )}
                    <span
                      className="text-[10px] text-muted"
                      title={`Content hash ${source.content_hash}`}
                    >
                      #{source.content_hash.slice(0, 8)}
                    </span>
                    <button
                      type="button"
                      onClick={() => onDelete(source.id)}
                      className="ml-auto text-[10px] text-muted hover:text-rose-400"
                    >
                      Remove
                    </button>
                  </div>
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export { SourceList };
