type BrowserChallenge = { ref: string; id: string; expires_at?: number };
type BrowserStatus = { valid: boolean; status: string };

/** Polling is scoped to this dialog lifetime; disposing it discards even late responses. */
export function createBrowserLoginPoller<T extends BrowserStatus>({
  challenges, read, onResult, onError, schedule = (tick) => {
    const timer = setInterval(tick, 1500);
    return () => clearInterval(timer);
  },
}: {
  challenges: BrowserChallenge[];
  read: (id: string, signal: AbortSignal) => Promise<T>;
  onResult: (challenge: BrowserChallenge, status: T) => void;
  onError: (challenge: BrowserChallenge, error: unknown, terminal: boolean, paused: boolean) => void;
  schedule?: (tick: () => void) => () => void;
}) {
  if (challenges.length === 0) return () => {};
  let disposed = false;
  const active = new Map<string, AbortController>();
  const finished = new Set<string>();
  const failures = new Map<string, number>();
  async function check(challenge: BrowserChallenge) {
    if (disposed || finished.has(challenge.id) || active.has(challenge.id) || active.size >= 2) return;
    const controller = new AbortController();
    active.set(challenge.id, controller);
    try {
      const status = await read(challenge.id, controller.signal);
      if (disposed) return;
      failures.delete(challenge.id);
      if (status.valid || status.status === "invalid") finished.add(challenge.id);
      onResult(challenge, status);
    } catch (error) {
      if (disposed) return;
      const code = typeof error === "object" && error !== null && "status" in error ? error.status : 0;
      const terminal = typeof code === "number" && code >= 400 && code < 500 && code !== 429;
      const attempts = (failures.get(challenge.id) ?? 0) + 1;
      failures.set(challenge.id, attempts);
      const paused = terminal || attempts >= 3;
      if (paused) finished.add(challenge.id);
      onError(challenge, error, terminal, paused);
    } finally {
      active.delete(challenge.id);
    }
  }
  const tick = () => { challenges.forEach((challenge) => { void check(challenge); }); };
  const clearTimer = schedule(tick);
  tick();
  return () => {
    disposed = true;
    clearTimer();
    active.forEach((controller) => controller.abort());
    active.clear();
  };
}
