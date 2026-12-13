/**
 * Per-Provider retry for the progressive stream views (issue #27).
 *
 * Both the entity list and the entity contents view offer the same retry:
 * re-read one Provider on its own (``?providerId=``) and replace its slot in
 * the results, leaving every other contribution visible. This composable owns
 * that logic once; each component supplies only what differs — the retry
 * URL, the stream reader, the end-status derivation, and how the merged
 * stream is stored back into its state.
 */
import { computed, ref, type ComputedRef, type Ref } from 'vue'
import { problemMessage } from './problem'
import type { ProviderSummary, StreamResponse } from './stream'

/** Per-Provider retry state: whether a retry is in flight, plus the scoped
 * error from the last failed attempt. One record keyed by Provider ID keeps
 * the two in lockstep instead of spreading parallel maps. */
export interface ProviderRetry {
  retrying: boolean
  error?: string
}

/** The part of a parsed stream the retry logic reads and rewrites: the
 * start-line Providers, the results keyed by Provider, and the optional end
 * line. Both documented streams share this shape; the result rows differ only
 * in their payload fields, which retry never touches. */
interface RetryStream {
  providers: ProviderSummary[]
  results: { providerId: string; status: string }[]
  end?: { status: string }
}

export function useProviderRetry<TStream extends RetryStream>(options: {
  /** The stream currently on screen; ``undefined`` before the first read
   * lands and while a load is in its loading phase. */
  current: () => TStream | undefined
  /** The URL that re-reads one Provider on its own. */
  url: (providerId: string) => string
  /** Read a retry response into a full stream. */
  read: (response: StreamResponse) => Promise<TStream>
  /** Derive the end status once every announced Provider has a result. */
  deriveEnd: (results: TStream['results']) => string
  /** Store the merged stream back into the component's state. */
  apply: (stream: TStream) => void
}): {
  /** Per-Provider retry progress and scoped errors, keyed by Provider ID. */
  retryState: Ref<Record<string, ProviderRetry>>
  /** Providers whose contribution is missing or degraded: partial, failed,
   * or absent from the results entirely. ``success`` is never retryable. */
  retryableProviders: ComputedRef<ProviderSummary[]>
  /** Re-read one Provider on its own and replace its slot. */
  retryProvider: (providerId: string) => Promise<void>
  /** Clear retry state for a fresh load. */
  reset: () => void
} {
  const retryState = ref<Record<string, ProviderRetry>>({})

  const retryableProviders = computed<ProviderSummary[]>(() => {
    const stream = options.current()
    if (stream === undefined) {
      return []
    }
    return stream.providers.filter((provider) => {
      const result = stream.results.find(
        (entry) => entry.providerId === provider.id,
      )
      return (
        result === undefined ||
        result.status === 'partial' ||
        result.status === 'failed'
      )
    })
  })

  function patch(providerId: string, retry: ProviderRetry): void {
    retryState.value = { ...retryState.value, [providerId]: retry }
  }

  /**
   * Merge one retry outcome into the current results, in place. A retry that
   * carries no line for the Provider drops the stale slot instead of
   * restoring stale data. The end status is re-derived once every Provider
   * the start line announced has a result, so a successful retry can clear a
   * stale partial/failed banner; otherwise the stream keeps its end (or stays
   * interrupted).
   */
  function mergeRetry(
    providerId: string,
    retry: TStream['results'][number] | undefined,
  ): void {
    const current = options.current()
    if (current === undefined) {
      return
    }
    const results = [...current.results]
    const index = results.findIndex((entry) => entry.providerId === providerId)
    if (retry !== undefined) {
      if (index === -1) {
        results.push(retry)
      } else {
        results[index] = retry
      }
    } else if (index !== -1) {
      results.splice(index, 1)
    }
    const covered = current.providers.every((provider) =>
      results.some((entry) => entry.providerId === provider.id),
    )
    options.apply({
      providers: current.providers,
      results,
      end: covered ? { status: options.deriveEnd(results) } : current.end,
    } as TStream)
  }

  /**
   * Re-read one Provider on its own (``?providerId=``) and replace its slot
   * in the results, leaving every other contribution visible. A retry that
   * fails keeps the previous result and reports a scoped error; the previous
   * error stays visible until a later attempt succeeds.
   */
  async function retryProvider(providerId: string): Promise<void> {
    if (
      options.current() === undefined ||
      retryState.value[providerId]?.retrying === true
    ) {
      return
    }
    patch(providerId, {
      retrying: true,
      error: retryState.value[providerId]?.error,
    })
    try {
      const response = await fetch(options.url(providerId))
      if (!response.ok) {
        throw new Error(problemMessage(await response.text(), response.status))
      }
      const retried = await options.read(response)
      mergeRetry(
        providerId,
        retried.results.find((entry) => entry.providerId === providerId),
      )
      // The replacement stands: clear the in-flight flag and any error.
      patch(providerId, { retrying: false })
    } catch (error) {
      patch(providerId, {
        retrying: false,
        error: `Retry failed: ${
          error instanceof Error ? error.message : String(error)
        }`,
      })
    }
  }

  function reset(): void {
    retryState.value = {}
  }

  return { retryState, retryableProviders, retryProvider, reset }
}