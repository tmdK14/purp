"use client";

import { useId } from "react";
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
import { parseApiTime } from "@/lib/format";

function fmtTime(ts: string): string {
  const d = new Date(parseApiTime(ts));
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

// Bare price sparkline for the detail header — no axes, no chrome, just motion.
export function Sparkline({
  data,
  up = true,
  height = 48,
}: {
  data: SeriesPoint[];
  up?: boolean;
  height?: number;
}) {
  const id = useId();
  const points = (data ?? []).filter((d) => d.value != null);
  if (points.length < 2) return null;
  const color = up ? "#34d399" : "#f87171";
  return (
    <ResponsiveContainer width="100%" height={height}>
      <AreaChart data={points} margin={{ top: 2, right: 0, bottom: 2, left: 0 }}>
        <defs>
          <linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={color} stopOpacity={0.3} />
            <stop offset="100%" stopColor={color} stopOpacity={0} />
          </linearGradient>
        </defs>
        <Area
          type="monotone"
          dataKey="value"
          stroke={color}
          strokeWidth={1.5}
          fill={`url(#${id})`}
          dot={false}
          isAnimationActive={false}
        />
      </AreaChart>
    </ResponsiveContainer>
  );
}

const EMPTY = (
  <div className="flex h-[180px] items-center justify-center rounded-lg border border-dashed border-edge text-center text-xs text-muted">
    Not enough history yet. Collector is still filling snapshots.
  </div>
);

export function ChartPanel({
  title,
  data,
  color = "#a78bfa",
  area = false,
  height = 180,
  headerRight,
}: {
  title: string;
  data: SeriesPoint[];
  color?: string;
  area?: boolean;
  height?: number;
  headerRight?: React.ReactNode;
}) {
  const points = (data ?? []).filter((d) => d.value != null);
  return (
    <div className="rounded-xl border border-edge bg-card p-3">
      {(title || headerRight) && (
        <div className="mb-2 flex items-center justify-between">
          <span className="font-mono text-[11px] font-medium uppercase tracking-wider text-muted">
            {title}
          </span>
          {headerRight}
        </div>
      )}
      {points.length < 2 ? (
        EMPTY
      ) : (
        <ResponsiveContainer width="100%" height={height}>
          {area ? (
            <AreaChart data={points} margin={{ top: 4, right: 8, bottom: 0, left: 0 }}>
              <defs>
                <linearGradient id={`g-${title}`} x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={color} stopOpacity={0.4} />
                  <stop offset="100%" stopColor={color} stopOpacity={0} />
                </linearGradient>
              </defs>
              <CartesianGrid stroke="#1b222b" vertical={false} />
              <XAxis dataKey="timestamp" tickFormatter={fmtTime} stroke="#7e8794" fontSize={11} />
              <YAxis stroke="#7e8794" fontSize={11} width={50} domain={["auto", "auto"]} />
              <Tooltip
                contentStyle={{
                  background: "#11151c",
                  border: "1px solid #1b222b",
                  borderRadius: 8,
                  color: "#e8ebf0",
                  fontSize: 12,
                  boxShadow: "0 4px 16px rgba(0,0,0,0.4)",
                }}
                labelFormatter={fmtTime}
              />
              <Area type="monotone" dataKey="value" stroke={color} fill={`url(#g-${title})`} />
            </AreaChart>
          ) : (
            <LineChart data={points} margin={{ top: 4, right: 8, bottom: 0, left: 0 }}>
              <CartesianGrid stroke="#1b222b" vertical={false} />
              <XAxis dataKey="timestamp" tickFormatter={fmtTime} stroke="#7e8794" fontSize={11} />
              <YAxis stroke="#7e8794" fontSize={11} width={50} domain={["auto", "auto"]} />
              <Tooltip
                contentStyle={{
                  background: "#11151c",
                  border: "1px solid #1b222b",
                  borderRadius: 8,
                  color: "#e8ebf0",
                  fontSize: 12,
                  boxShadow: "0 4px 16px rgba(0,0,0,0.4)",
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
