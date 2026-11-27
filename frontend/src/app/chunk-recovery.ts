interface ChunkRecovery {
  build: string;
  getItem: (key: string) => string | null;
  setItem: (key: string, value: string) => void;
  reload: () => void;
}

const recoveryKey = "api-manager:chunk-recovery";

export function isChunkLoadError(error: unknown): boolean {
  if (!(error instanceof Error)) return false;
  return /Failed to fetch dynamically imported module|Importing a module script failed|error loading dynamically imported module|Loading chunk [\w-]+ failed|Unable to preload CSS/i.test(error.message);
}

export async function loadPageModule<T>(loader: () => Promise<T>, recovery: ChunkRecovery): Promise<T> {
  try {
    return await loader();
  } catch (error) {
    if (isChunkLoadError(error)) {
      try {
        // Keep the marker across successful chunks too: a broken deployment must
        // not reload on every navigation. A new bundle URL gets a fresh attempt.
        if (recovery.getItem(recoveryKey) !== recovery.build) {
          recovery.setItem(recoveryKey, recovery.build);
          recovery.reload();
          return await new Promise<T>(() => {});
        }
      } catch {
        // Without session storage we cannot bound reloads across documents.
      }
    }
    throw error;
  }
}
