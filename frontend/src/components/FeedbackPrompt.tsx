"use client";

import { useState } from "react";
import { useHistoryEntry, useSaveFeedback } from "@/hooks/useHistory";
import type { Rating } from "@/types";

// "Was this diagnosis helpful?" — saved with the investigation in the history.
export default function FeedbackPrompt({ investigationId }: { investigationId: string }) {
  const { data: entry } = useHistoryEntry(investigationId);
  const saveFeedback = useSaveFeedback(investigationId);
  // What is being typed; null when the box shows the saved note.
  const [draft, setDraft] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  if (!entry) return null;
  const rating = entry.feedback;
  const savedNote = entry.feedback_note ?? "";
  const note = draft ?? savedNote;
  const noteChanged = note.trim() !== savedNote;

  async function save(next: Rating, nextNote?: string | null) {
    try {
      await saveFeedback(next, nextNote);
    } catch {
      setError("Could not save your feedback.");
      return false;
    }
    setError(null);
    return true;
  }

  async function sendNote(event: React.FormEvent) {
    event.preventDefault();
    if (!rating || !noteChanged) return;
    // Keep what was typed while saving.
    if (await save(rating, note.trim() || null)) setDraft((current) => (current === note ? null : current));
  }

  const button = (value: Rating, label: string) => (
    <button
      type="button"
      onClick={() => void save(value)}
      aria-pressed={rating === value}
      className={
        rating === value
          ? "rounded-md border border-slate-900 bg-slate-900 px-3 py-1 text-xs text-white"
          : "rounded-md border border-slate-300 px-3 py-1 text-xs text-slate-700 hover:bg-slate-100"
      }
    >
      {label}
    </button>
  );

  return (
    <div className="rounded-lg border border-slate-200 bg-white px-5 py-3 text-sm">
      <div className="flex flex-wrap items-center gap-3">
        <span className="text-slate-700">
          {rating ? "Thanks for the feedback." : "Was this diagnosis helpful?"}
        </span>
        {button("helpful", "👍 Yes")}
        {button("not_helpful", "👎 No")}
      </div>
      {rating === "not_helpful" && (
        <form onSubmit={sendNote} className="mt-3 flex gap-2">
          <input
            value={note}
            onChange={(e) => setDraft(e.target.value === savedNote ? null : e.target.value)}
            aria-label="What was wrong or missing?"
            maxLength={2000}
            placeholder="What was wrong or missing? (optional)"
            className="min-w-0 flex-1 rounded-md border border-slate-300 px-3 py-1.5 text-sm focus:border-slate-900 focus:outline-none"
          />
          <button
            type="submit"
            disabled={!noteChanged}
            className="rounded-md border border-slate-300 px-3 py-1.5 text-xs text-slate-700 hover:bg-slate-100 disabled:cursor-default disabled:opacity-60 disabled:hover:bg-transparent"
          >
            {savedNote && !noteChanged ? "Saved" : "Save"}
          </button>
        </form>
      )}
      {error && <p className="mt-2 text-xs text-red-700">{error}</p>}
    </div>
  );
}
