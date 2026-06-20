"use client";

import {
  Area,
  AreaChart,
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { SeriesPoint } from "@/lib/types";

function fmtTime(ts: string): string {
  const d = new Date(ts);
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

const EMPTY = (
  <div className="flex h-[180px] items-center justify-center rounded-lg border border-dashed border-edge text-center text-xs text-muted">
    Not enough historical data yet. Run the collector for more snapshots.
  </div>
);

export function ChartPanel({
  title,
  data,
  color = "#7c3aed",
  area = false,
}: {
  title: string;
  data: SeriesPoint[];
  color?: string;
  area?: boolean;
}) {
  const points = (data ?? []).filter((d) => d.value != null);
  return (
    <div className="rounded-lg border border-edge bg-card p-3">
      <div className="mb-2 text-xs font-medium uppercase tracking-wide text-muted">
        {title}
      </div>
      {points.length < 2 ? (
        EMPTY
      ) : (
        <ResponsiveContainer width="100%" height={180}>
          {area ? (
            <AreaChart data={points} margin={{ top: 4, right: 8, bottom: 0, left: 0 }}>
              <defs>
                <linearGradient id={`g-${title}`} x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={color} stopOpacity={0.4} />
                  <stop offset="100%" stopColor={color} stopOpacity={0} />
                </linearGradient>
              </defs>
              <CartesianGrid stroke="#e6e6e8" vertical={false} />
              <XAxis dataKey="timestamp" tickFormatter={fmtTime} stroke="#6b7280" fontSize={11} />
              <YAxis stroke="#6b7280" fontSize={11} width={50} domain={["auto", "auto"]} />
              <Tooltip
                contentStyle={{
                  background: "#ffffff",
                  border: "1px solid #e6e6e8",
                  borderRadius: 8,
                  color: "#0a0a0a",
                  fontSize: 12,
                  boxShadow: "0 4px 12px rgba(0,0,0,0.08)",
                }}
                labelFormatter={fmtTime}
              />
              <Area type="monotone" dataKey="value" stroke={color} fill={`url(#g-${title})`} />
            </AreaChart>
          ) : (
            <LineChart data={points} margin={{ top: 4, right: 8, bottom: 0, left: 0 }}>
              <CartesianGrid stroke="#e6e6e8" vertical={false} />
              <XAxis dataKey="timestamp" tickFormatter={fmtTime} stroke="#6b7280" fontSize={11} />
              <YAxis stroke="#6b7280" fontSize={11} width={50} domain={["auto", "auto"]} />
              <Tooltip
                contentStyle={{
                  background: "#ffffff",
                  border: "1px solid #e6e6e8",
                  borderRadius: 8,
                  color: "#0a0a0a",
                  fontSize: 12,
                  boxShadow: "0 4px 12px rgba(0,0,0,0.08)",
                }}
                labelFormatter={fmtTime}
              />
              <Line type="monotone" dataKey="value" stroke={color} dot={false} strokeWidth={2} />
            </LineChart>
          )}
        </ResponsiveContainer>
      )}
    </div>
  );
}
