"use client";

import { useState } from "react";
import DiagnosisCard from "@/components/DiagnosisCard";
import FeedbackPrompt from "@/components/FeedbackPrompt";
import HistoryTable from "@/components/ui/HistoryTable";
import { useHistory, useHistoryEntry } from "@/hooks/useHistory";

function SavedDiagnosis({ id }: { id: string }) {
  const { data: entry, isError } = useHistoryEntry(id);

  if (entry) {
    return (
      <div className="space-y-4">
        <DiagnosisCard diagnosis={entry.diagnosis} />
        {!entry.diagnosis.error && <FeedbackPrompt investigationId={id} initial={entry.feedback} />}
      </div>
    );
  }
  if (isError) {
    return <p className="text-[13px] text-red-ink">Could not load this diagnosis.</p>;
  }
  return <p className="text-[13px] text-ink-2">Loading diagnosis...</p>;
}

export default function HistoryList() {
  const { data: rows, isError } = useHistory();
  const [expandedId, setExpandedId] = useState<string | null>(null);

  return (
    <section aria-labelledby="history-heading">
      <h2 id="history-heading" className="mb-1 px-0.5 text-[14px] font-semibold text-ink">
        Recent investigations
      </h2>
      {rows?.length ? (
        <HistoryTable
          rows={rows}
          expandedId={expandedId}
          onToggle={(id) => setExpandedId(expandedId === id ? null : id)}
          renderExpanded={(id) => <SavedDiagnosis id={id} />}
        />
      ) : (
        <p className="rounded-card bg-surface px-4 py-3 text-[13px] text-ink-2 shadow-card">
          {rows ? "No investigations yet." : isError ? "Could not load history." : "Loading history..."}
        </p>
      )}
    </section>
  );
}
