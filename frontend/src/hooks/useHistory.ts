"use client";

import { useCallback } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { getHistory, getHistoryEntry, saveFeedback } from "@/services/api";
import type { HistoryEntry, Rating } from "@/types";

const LIST_KEY = ["history"];
const entryKey = (id: string) => ["history-entry", id];

// The most recent investigations.
export function useHistory() {
  return useQuery({
    queryKey: LIST_KEY,
    queryFn: getHistory,
    // Recover by itself when the backend comes back.
    refetchInterval: (query) => (query.state.status === "error" ? 5_000 : false),
    // Pick up investigations run in another tab.
    refetchOnWindowFocus: true,
  });
}

export function useRefreshHistory() {
  const client = useQueryClient();
  return useCallback(() => void client.invalidateQueries({ queryKey: LIST_KEY }), [client]);
}

// One saved investigation with its full diagnosis.
export function useHistoryEntry(id: string) {
  return useQuery({
    queryKey: entryKey(id),
    queryFn: () => getHistoryEntry(id),
    refetchInterval: (query) => (query.state.status === "error" ? 5_000 : false),
  });
}

export function useSaveFeedback(id: string) {
  const client = useQueryClient();
  return useCallback(
    // Leave `note` undefined to keep the saved note.
    async (rating: Rating, note?: string | null) => {
      await saveFeedback(id, rating, note);
      // Show it everywhere this investigation is open. A fetch that started
      // before the save would bring the old feedback back.
      await client.cancelQueries({ queryKey: entryKey(id) });
      client.setQueryData<HistoryEntry>(
        entryKey(id),
        (entry) => entry && { ...entry, feedback: rating, feedback_note: note === undefined ? entry.feedback_note : note },
      );
    },
    [client, id],
  );
}
