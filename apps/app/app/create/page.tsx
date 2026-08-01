"use client";
import React from "react";
import { CreationFlow } from "@/features/live-agents/creation-flow";
import { useQueryParam } from "@/lib/use-query-param";

export default function CreatePage() {
  const id = useQueryParam("id");
  const agentId = id ? Number(id) : null;
  return (
    <main className="mx-auto max-w-3xl p-6" data-testid="create-page">
      <h1 className="text-lg font-semibold">Create a live agent</h1>
      {agentId === null ? (
        <p className="mt-2 text-sm text-muted">Start a draft to begin the guided setup.</p>
      ) : (
        <div className="mt-4"><CreationFlow agentId={agentId} /></div>
      )}
    </main>
  );
}
