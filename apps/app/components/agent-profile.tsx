"use client";

import type { AgentProfile } from "@/lib/types";

/** The AI's interpretation, in plain language, with its gaps stated.
 *
 * Limitations and missing information are rendered as prominently as the
 * capabilities. A profile that quietly omits what it could not express is the
 * failure this panel exists to prevent.
 */
function AgentProfileCard({ profile }: { profile: AgentProfile | null }) {
  if (!profile) {
    return (
      <div className="rounded-lg border border-edge bg-card p-4 text-sm text-muted">
        No interpretation yet.
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <div className="rounded-lg border border-edge bg-card p-4">
        <div className="mb-2 flex items-baseline justify-between gap-3">
          <h3 className="text-sm font-semibold text-ink">What this agent will do</h3>
          <span className="shrink-0 text-[11px] text-muted">
            v{profile.version} · {profile.created_by === "ai" ? "interpreted" : "template"}
          </span>
        </div>
        <p className="text-sm leading-relaxed text-ink/90">
          {profile.goal_summary || "No summary available."}
        </p>
      </div>

      <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-edge bg-edge sm:grid-cols-3">
        <Field label="Markets" value={profile.markets.join(", ") || "not specified"} />
        <Field label="Venues" value={profile.venues.join(", ") || "—"} />
        <Field label="Horizon" value={profile.time_horizon || "—"} />
        <Field label="Style" value={profile.trading_style || "—"} />
        <Field label="Risk posture" value={profile.risk_posture || "—"} />
        <Field label="Frequency" value={profile.operating_frequency || "—"} />
      </dl>

      {profile.capabilities.length > 0 && (
        <List title="Can do" items={profile.capabilities} tone="text-ink/80" />
      )}
      {profile.limitations.length > 0 && (
        <List
          title="Cannot do"
          items={profile.limitations}
          tone="text-amber-300/90"
          hint="Stated explicitly rather than left implied."
        />
      )}
      {profile.missing_info.length > 0 && (
        <List
          title="Still unclear"
          items={profile.missing_info}
          tone="text-muted"
          hint="Answer these in the conversation to sharpen the interpretation."
        />
      )}
    </div>
  );
}

function Field({ label, value }: { label: string; value: string }) {
  return (
    <div className="bg-card p-3">
      <dt className="text-[11px] uppercase tracking-wide text-muted">{label}</dt>
      <dd className="mt-0.5 truncate text-sm text-ink" title={value}>
        {value}
      </dd>
    </div>
  );
}

function List({
  title, items, tone, hint,
}: { title: string; items: string[]; tone: string; hint?: string }) {
  return (
    <div className="rounded-lg border border-edge bg-card p-4">
      <h4 className="text-sm font-semibold text-ink">{title}</h4>
      {hint && <p className="mt-0.5 text-[11px] text-muted">{hint}</p>}
      <ul className="mt-2 space-y-1.5">
        {items.map((item) => (
          <li key={item} className={`flex gap-2 text-sm leading-snug ${tone}`}>
            <span aria-hidden className="mt-[7px] h-1 w-1 shrink-0 rounded-full bg-current opacity-60" />
            <span>{item}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export { AgentProfileCard };
