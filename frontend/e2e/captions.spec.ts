import { expect, test, type Page, type Route } from '@playwright/test'
import { CORS_HEADERS, json } from './support/http'

// Ticket 02: caption sync and editing at the browser seam. The fake API
// returns the exact payloads the backend sends; no server or provider needed.

const LESSON = {
  id: 'L1',
  course_id: 'C1',
  title: 'درس التفريغ',
  description: null,
  lesson_date: null,
  pages_from: null,
  pages_to: null,
  media_type: 'audio',
  status: 'ready',
  transcription_status: 'ready',
  transcription_error: null,
  captions_version: 1,
  attachment_count: 0,
  audio_key: 'courses/C1/lessons/L1/audio.mp3',
  transcript_voice: 'أول ثاني',
  transcript_raw: 'أول ثاني',
  transcript_book: '',
  can_manage: false,
  created_at: '2026-01-01T00:00:00Z',
}

const VTT =
  'WEBVTT\n\n00:00:00.000 --> 00:00:01.500\nأول\n\n00:00:02.000 --> 00:00:03.500\nثاني\n'

function silentWav(): Buffer {
  const rate = 8000
  const samples = rate // one second of silence
  const buf = Buffer.alloc(44 + samples * 2)
  buf.write('RIFF', 0)
  buf.writeUInt32LE(36 + samples * 2, 4)
  buf.write('WAVE', 8)
  buf.write('fmt ', 12)
  buf.writeUInt32LE(16, 16)
  buf.writeUInt16LE(1, 20)
  buf.writeUInt16LE(1, 22)
  buf.writeUInt32LE(rate, 24)
  buf.writeUInt32LE(rate * 2, 28)
  buf.writeUInt16LE(2, 32)
  buf.writeUInt16LE(16, 34)
  buf.write('data', 36)
  buf.writeUInt32LE(samples * 2, 40)
  return buf
}

async function installApi(page: Page, role: 'student' | 'teacher', putBodies: unknown[]) {
  // A real, decodable WAV keeps the <audio> element mounted; an unresolved
  // media host would flip the player into its failure card in e2e.
  await page.route('https://media.test/**', (route) =>
    route.fulfill({ status: 200, contentType: 'audio/wav', body: silentWav() }),
  )
  await page.addInitScript(() => localStorage.setItem('mj_access', 'e2e-token'))
  await page.route('**/api/v1/**', async (route: Route) => {
    const request = route.request()
    const method = request.method()
    const path = new URL(request.url()).pathname.replace(/^.*\/api\/v1/, '') || '/'
    if (method === 'OPTIONS') return json(route, null, 204)

    if (path === '/auth/me') {
      return json(route, {
        id: role === 'teacher' ? 'T1' : 'S1',
        email: `${role}@example.com`,
        full_name: role,
        role,
        is_verified: true,
      })
    }
    if (path === '/courses/C1') {
      return json(route, { id: 'C1', title: 'سلسلة', book_title: null })
    }
    if (path === '/courses/C1/lessons') return json(route, [])
    if (path === '/courses/C1/lessons/L1/attachments') return json(route, [])
    if (path === '/lessons/L1') {
      return json(route, { ...LESSON, can_manage: role === 'teacher' })
    }
    if (path === '/lessons/L1/play') {
      return json(route, { playback_url: 'https://media.test/audio.wav', expires_in: 3600 })
    }
    if (path === '/lessons/L1/captions.vtt') {
      return route.fulfill({
        status: 200,
        contentType: 'text/vtt',
        headers: { ...CORS_HEADERS },
        body: VTT,
      })
    }
    if (path === '/lessons/L1/captions' && method === 'GET') {
      return json(route, {
        status: 'ready',
        segments: [
          { start_ms: 0, end_ms: 1500, text: 'أول' },
          { start_ms: 2000, end_ms: 3500, text: 'ثاني' },
        ],
      })
    }
    if (path === '/lessons/L1/captions' && method === 'PUT') {
      const body = request.postDataJSON()
      putBodies.push(body)
      return json(route, { status: 'ready', segments: body.segments })
    }
    return json(route, { detail: 'Not found.' }, 404)
  })
}

async function seek(page: Page, time: number, event: 'seeked' | 'timeupdate' | 'play' | 'pause') {
  await page.locator('audio').evaluate(
    (el, { time, event }) => {
      Object.defineProperty(el, 'currentTime', { value: time, writable: true, configurable: true })
      el.dispatchEvent(new Event(event))
    },
    { time, event },
  )
}

test('student captions follow seek, pause and resume', async ({ page }) => {
  await installApi(page, 'student', [])
  await page.goto('/lessons/L1')
  const cue = page.getByTestId('caption-cue')
  await expect(cue).toBeVisible()
  await expect(cue).toHaveAttribute('dir', 'rtl')

  await page.locator('audio').evaluate((el) => {
    Object.defineProperty(el, 'duration', { value: 10, configurable: true })
    el.dispatchEvent(new Event('loadedmetadata'))
  })
  await seek(page, 0.5, 'timeupdate')
  await expect(cue).toHaveText('أول')

  await seek(page, 2.5, 'seeked')
  await expect(cue).toHaveText('ثاني')

  await seek(page, 2.5, 'pause')
  await expect(cue).toHaveText('ثاني')

  await seek(page, 0.5, 'play')
  await expect(cue).toHaveText('أول')

  await seek(page, 4, 'timeupdate')
  await expect(cue).toHaveText('')
})

test('teacher edits a caption and the PUT rebuilds the track', async ({ page }) => {
  const putBodies: unknown[] = []
  await installApi(page, 'teacher', putBodies)
  await page.goto('/teach/courses/C1/lessons/L1')

  const panel = page.getByRole('region', { name: 'التفريغ والنصوص' })
  const first = panel.getByLabel('النصوص المصاحبة للتسجيل 1')
  await expect(first).toHaveValue('أول')
  await first.fill('نص معدّل من المعلّم')
  await panel.getByRole('button', { name: 'حفظ التفريغ' }).click()

  await expect.poll(() => putBodies.length).toBe(1)
  const body = putBodies[0] as { segments: Array<{ text: string }> }
  expect(body.segments[0].text).toBe('نص معدّل من المعلّم')
  await expect(page.getByText('حُفظ التفريغ')).toBeVisible()
})
