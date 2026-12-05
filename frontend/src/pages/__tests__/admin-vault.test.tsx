import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { VaultPage } from '../Vault'
import { ToastProvider } from '../../components/Toast'

const KEY = {
  id: 'K1',
  provider: 'groq',
  model: 'llama-3.3-70b-versatile',
  key_hint: '1234',
  weight: 1,
  is_active: true,
  quota: null,
  last_used_at: null,
  cooldown_until: null,
  created_at: '2026-11-29T00:00:00Z',
}

function renderVault() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <MemoryRouter>
          <VaultPage />
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  )
}

describe('admin vault', () => {
  beforeEach(() => vi.unstubAllGlobals())

  it('shows only masked key hints — never the plaintext secret', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        const u = String(url)
        if (u.endsWith('/admin/llm-keys')) {
          return new Response(JSON.stringify({ keys: [KEY] }), { status: 200 })
        }
        if (u.endsWith('/admin/llm-keys/usage?limit=50')) {
          return new Response(JSON.stringify({ entries: [] }), { status: 200 })
        }
        return new Response(JSON.stringify({ detail: 'Not found' }), { status: 404 })
      }),
    )

    renderVault()

    expect(await screen.findByText(/llama-3\.3-70b-versatile/)).toBeInTheDocument()
    expect(screen.getByText(/••••1234/)).toBeInTheDocument()
    expect(document.body.textContent).not.toContain('gsk_super-secret-1234')
  })

  it('shows redacted provider diagnostics in the admin usage log (ticket 02)', async () => {
    const entry = {
      id: 'U1',
      call_id: 'call-1',
      key_id: 'K1',
      provider: 'groq',
      model: 'whisper-large-v3',
      purpose: 'transcription',
      outcome: 'provider_error',
      tokens_in: null,
      tokens_out: null,
      latency_ms: 42,
      error: 'upstream returned 503 [redacted]',
      created_at: '2026-12-02T00:00:00Z',
    }
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        const u = String(url)
        if (u.endsWith('/admin/llm-keys')) {
          return new Response(JSON.stringify({ keys: [KEY] }), { status: 200 })
        }
        if (u.endsWith('/admin/llm-keys/usage?limit=50')) {
          return new Response(JSON.stringify({ entries: [entry] }), { status: 200 })
        }
        return new Response(JSON.stringify({ detail: 'Not found' }), { status: 404 })
      }),
    )

    renderVault()

    expect(await screen.findByText(/upstream returned 503/)).toBeInTheDocument()
    expect(screen.getByText(/whisper-large-v3/)).toBeInTheDocument()
  })

  it('adds a key through the modal and posts the secret only to the API', async () => {
    const posts: Array<{ url: string; body: Record<string, unknown> }> = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        const u = String(url)
        const method = (init?.method ?? 'GET').toUpperCase()
        if (u.endsWith('/admin/llm-keys') && method === 'GET') {
          return new Response(JSON.stringify({ keys: [] }), { status: 200 })
        }
        if (u.endsWith('/admin/llm-keys/usage?limit=50')) {
          return new Response(JSON.stringify({ entries: [] }), { status: 200 })
        }
        if (u.endsWith('/admin/llm-keys') && method === 'POST') {
          posts.push({ url: u, body: JSON.parse(String(init?.body)) as Record<string, unknown> })
          return new Response(JSON.stringify(KEY), { status: 201 })
        }
        return new Response(JSON.stringify({ detail: 'Not found' }), { status: 404 })
      }),
    )

    renderVault()

    fireEvent.click(await screen.findByRole('button', { name: 'إضافة مفتاح' }))
    const dialog = await screen.findByRole('dialog', { name: 'إضافة مفتاح مزوّد' })
    fireEvent.change(screen.getByLabelText('الطراز'), { target: { value: 'llama-3.3-70b-versatile' } })
    fireEvent.change(screen.getByLabelText('المفتاح'), {
      target: { value: 'gsk_super-secret-1234' },
    })
    fireEvent.click(withinDialog(dialog, 'إضافة مفتاح'))

    await waitFor(() => expect(posts).toHaveLength(1))
    expect(posts[0].body.api_key).toBe('gsk_super-secret-1234')
    expect(document.body.textContent).not.toContain('gsk_super-secret-1234')
  })

  it('runs the probe and shows the classified result with skipped keys', async () => {
    let testCalls = 0
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        const u = String(url)
        const method = (init?.method ?? 'GET').toUpperCase()
        if (u.endsWith('/admin/llm-keys') && method === 'GET') {
          return new Response(JSON.stringify({ keys: [KEY] }), { status: 200 })
        }
        if (u.endsWith('/admin/llm-keys/usage?limit=50')) {
          return new Response(
            JSON.stringify({
              entries: [
                {
                  id: 'U1',
                  call_id: 'C1',
                  key_id: 'K1',
                  provider: 'groq',
                  model: KEY.model,
                  purpose: 'test',
                  outcome: 'success',
                  tokens_in: 4,
                  tokens_out: 2,
                  latency_ms: 12,
                  error: null,
                  created_at: '2026-11-29T00:00:00Z',
                },
              ],
            }),
            { status: 200 },
          )
        }
        if (u.endsWith('/admin/llm-keys/test') && method === 'POST') {
          testCalls += 1
          return new Response(
            JSON.stringify({
              ok: true,
              call_id: 'C1',
              provider: 'groq',
              key_hint: '1234',
              model: KEY.model,
              outcome: 'success',
              latency_ms: 12,
              tokens_in: 4,
              tokens_out: 2,
              error: null,
              skipped: [],
            }),
            { status: 200 },
          )
        }
        return new Response(JSON.stringify({ detail: 'Not found' }), { status: 404 })
      }),
    )

    renderVault()

    const testButton = await screen.findByRole('button', { name: 'اختبار المفتاح' })
    fireEvent.click(testButton)

    expect(await screen.findByText('نجح الاختبار')).toBeInTheDocument()
    expect(screen.getByText('نجح')).toBeInTheDocument()
    await waitFor(() => expect(testCalls).toBe(1))
  })

  it('maps the busy error to Arabic copy', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        const u = String(url)
        const method = (init?.method ?? 'GET').toUpperCase()
        if (u.endsWith('/admin/llm-keys') && method === 'GET') {
          return new Response(JSON.stringify({ keys: [KEY] }), { status: 200 })
        }
        if (u.endsWith('/admin/llm-keys/usage?limit=50')) {
          return new Response(JSON.stringify({ entries: [] }), { status: 200 })
        }
        if (u.endsWith('/admin/llm-keys/test') && method === 'POST') {
          return new Response(
            JSON.stringify({ detail: 'All AI provider keys are exhausted or disabled.' }),
            { status: 503 },
          )
        }
        return new Response(JSON.stringify({ detail: 'Not found' }), { status: 404 })
      }),
    )

    renderVault()

    fireEvent.click(await screen.findByRole('button', { name: 'اختبار المفتاح' }))
    expect(await screen.findByText(/غير متاحة حاليًا/)).toBeInTheDocument()
    expect(document.body.textContent).not.toContain('try again')
  })
})

function withinDialog(dialog: HTMLElement, name: string): HTMLElement {
  const buttons = Array.from(dialog.querySelectorAll('button'))
  const match = buttons.find((b) => b.textContent?.trim() === name)
  if (!match) throw new Error(`no button "${name}" in dialog`)
  return match
}
