"use client";

import axios from "axios";
import { useCallback, useEffect, useState } from "react";
import { getErrorMessage } from "./api";

// Poll only after the previous request finishes. Ignore stale responses when
// a filter, a job ID, or the signed-in session changes.
export function useResource<T>(
  load: () => Promise<T>, enabled: boolean, interval = 0, watch?: (value: T) => boolean,
) {
  const [state, setState] = useState<{ value?: T; error?: string }>({});
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision(n => n + 1), []);

  useEffect(() => {
    if (!enabled) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function update() {
      try {
        const value = await load();
        if (!active) return;
        setState({ value });
        if (watch && !watch(value)) return;
      } catch (err) {
        if (!active) return;
        const error = getErrorMessage(err, "Unable to load data. Please try again.");
        if (axios.isAxiosError(err) && err.response?.status === 401) {
          setState({ error });
          return;
        }
        setState(prev => ({ ...prev, error }));
      }
      if (interval) timer = setTimeout(update, interval);
    }
    void update();
    return () => { active = false; clearTimeout(timer); };
  }, [enabled, interval, load, watch, revision]);

  return { ...state, refresh };
}
