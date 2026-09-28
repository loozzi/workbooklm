"use client";

import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";

interface SuggestionsResponse {
  answer_id: string;
  questions: string[];
}

// One request per answer per page load: a remount (or React's double effect in dev)
// reuses it rather than paying for a second model call.
const inflight = new Map<string, Promise<string[]>>();

function fetchFollowups(answerId: string, token: string): Promise<string[]> {
  let request = inflight.get(answerId);
  if (!request) {
    request = apiFetch<SuggestionsResponse>(`/chat/answers/${answerId}/suggestions`, { token, method: "POST" })
      .then((r) => r.questions)
      .catch(() => {
        inflight.delete(answerId); // a failure is worth asking again next time
        return [];
      });
    inflight.set(answerId, request);
  }
  return request;
}

/**
 * Follow-up questions for one answer. Saved ones (from the transcript) are used as
 * they are; otherwise they are asked for once the answer is final — never on the
 * answer's own thread, so the answer never waits on them.
 */
export function useFollowups(answerId: string | null, saved: string[] | undefined, token: string) {
  const [state, setState] = useState<{ answerId: string | null; questions: string[] | null }>({
    answerId: null,
    questions: null,
  });
  const known = saved && saved.length > 0 ? saved : null;

  useEffect(() => {
    if (!answerId || known) return;
    let live = true;
    fetchFollowups(answerId, token).then((questions) => {
      if (live) setState({ answerId, questions });
    });
    return () => {
      live = false;
    };
  }, [answerId, known, token]);

  if (!answerId) return { questions: [], loading: false };
  if (known) return { questions: known, loading: false };
  const questions = state.answerId === answerId ? state.questions : null;
  return { questions: questions ?? [], loading: questions === null };
}
