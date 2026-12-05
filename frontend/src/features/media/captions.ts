// WebVTT parsing for the caption overlay (ticket 02).
//
// A native <track> cannot carry the Bearer token the captions endpoint
// requires, so the player gets the VTT as authenticated text and parses the
// cues itself. Parsing is pure and separately testable; the player only needs
// `cueAt` at the current audio time.

export type Cue = { start: number; end: number; text: string }

const TIMING =
  /^\s*(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})\s*-->\s*(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})/

function seconds(hours: string | undefined, minutes: string, secs: string, millis: string): number {
  return (
    Number(hours ?? 0) * 3600 +
    Number(minutes) * 60 +
    Number(secs) +
    Number(millis) / 10 ** millis.length
  )
}

export function parseVtt(vtt: string): Cue[] {
  const cues: Cue[] = []
  const lines = vtt.replace(/\r\n/g, '\n').split('\n')
  let pending: { start: number; end: number } | null = null
  let text: string[] = []

  const flush = () => {
    if (pending && text.some((line) => line.trim())) {
      cues.push({ ...pending, text: text.join('\n').trim() })
    }
    pending = null
    text = []
  }

  for (const line of lines) {
    const match = TIMING.exec(line)
    if (match) {
      flush()
      const [, sh, sm, ss, sms, eh, em, es, ems] = match
      pending = {
        start: seconds(sh, sm, ss, sms),
        end: seconds(eh, em, es, ems),
      }
      continue
    }
    if (pending === null) continue
    // A blank line ends a cue; WEBVTT/NOTE headers and cue identifiers before
    // a timing line are ignored. Cue settings after the timestamp live on the
    // timing line and are already consumed by the regex.
    if (!line.trim()) flush()
    else if (!/^WEBVTT\b/.test(line) && !/^NOTE\b/.test(line)) text.push(line)
  }
  flush()
  return cues.sort((a, b) => a.start - b.start)
}

export function cueAt(cues: Cue[], time: number): Cue | null {
  // Cues are ordered and non-overlapping (the backend validates that), so a
  // linear scan is both correct and cheap for a lesson transcript.
  for (const cue of cues) {
    if (time < cue.start) return null
    if (time < cue.end) return cue
  }
  return null
}
