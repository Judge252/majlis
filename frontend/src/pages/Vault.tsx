import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError } from '../api/client'
import { api } from '../api/http'
import type { LlmKeyOut, LlmKeyListOut, LlmProvider, LlmTestOut, LlmUsageListOut } from '../api/types'
import { ConfirmDialog } from '../components/ConfirmDialog'
import { Fab } from '../components/Fab'
import { Modal } from '../components/Modal'
import { useToast } from '../components/Toast'
import { detailById, llmOutcomeAr, localizeDetail, str } from '../i18n'
import { btnPrimary, fieldCls, fieldStyle } from './Auth'

const PROVIDERS: LlmProvider[] = ['groq', 'openrouter', 'gemini']

type KeyForm = {
  provider: LlmProvider
  model: string
  api_key: string
  weight: number
  quota: string
}

const emptyForm = (): KeyForm => ({
  provider: 'groq',
  model: '',
  api_key: '',
  weight: 1,
  quota: '',
})

function stamp(value: string | null | undefined): string {
  if (!value) return '—'
  return new Date(value).toLocaleString('ar')
}

function errorToast(e: unknown, toast: (msg: string) => void): void {
  toast(e instanceof ApiError ? localizeDetail(e.detail) : str.vaultTestFailed)
}

export function VaultPage() {
  const qc = useQueryClient()
  const { toast } = useToast()
  const [editing, setEditing] = useState<KeyForm | null>(null)
  const [rotating, setRotating] = useState<LlmKeyOut | null>(null)
  const [newSecret, setNewSecret] = useState('')
  const [confirmDelete, setConfirmDelete] = useState<LlmKeyOut | null>(null)
  const [result, setResult] = useState<LlmTestOut | null>(null)
  const [usageLimit, setUsageLimit] = useState(50)

  const keys = useQuery({
    queryKey: ['vault-keys'],
    queryFn: () => api.get<LlmKeyListOut>('/admin/llm-keys'),
  })
  const usage = useQuery({
    queryKey: ['vault-usage', usageLimit],
    queryFn: () => api.get<LlmUsageListOut>(`/admin/llm-keys/usage?limit=${usageLimit}`),
  })

  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ['vault-keys'] })
    void qc.invalidateQueries({ queryKey: ['vault-usage'] })
  }

  const addKey = useMutation({
    mutationFn: (form: KeyForm) =>
      api.post('/admin/llm-keys', {
        provider: form.provider,
        model: form.model.trim(),
        api_key: form.api_key.trim(),
        weight: form.weight,
        quota: form.quota ? Number(form.quota) : null,
      }),
    onSuccess: () => {
      setEditing(null)
      toast(str.vaultKeyAdded)
      invalidate()
    },
    onError: (e) => errorToast(e, toast),
  })

  const rotate = useMutation({
    mutationFn: () =>
      api.patch(`/admin/llm-keys/${rotating?.id}`, { api_key: newSecret.trim() }),
    onSuccess: () => {
      setRotating(null)
      setNewSecret('')
      toast(str.vaultKeyRotated)
      invalidate()
    },
    onError: (e) => errorToast(e, toast),
  })

  const toggle = useMutation({
    mutationFn: (key: LlmKeyOut) =>
      api.patch(`/admin/llm-keys/${key.id}`, { is_active: !key.is_active }),
    onSuccess: () => {
      toast(str.vaultKeyToggled)
      invalidate()
    },
    onError: (e) => errorToast(e, toast),
  })

  const remove = useMutation({
    mutationFn: () => api.delete(`/admin/llm-keys/${confirmDelete?.id}`),
    onSuccess: () => {
      setConfirmDelete(null)
      toast(str.vaultKeyDeleted)
      invalidate()
    },
    onError: (e) => errorToast(e, toast),
  })

  const test = useMutation({
    mutationFn: (provider: LlmProvider) =>
      api.post<LlmTestOut>('/admin/llm-keys/test', { provider }),
    onSuccess: (data) => {
      setResult(data)
      toast(data.ok ? str.vaultTestDone : str.vaultTestFailed)
      invalidate()
    },
    onError: (e) => {
      setResult(null)
      if (e instanceof ApiError && e.status === 503) {
        toast(detailById('llm_all_keys_unavailable'))
      } else {
        errorToast(e, toast)
      }
    },
  })

  const items = keys.data?.keys ?? []
  const rows = usage.data?.entries ?? []

  return (
    <main className="mx-auto w-full max-w-5xl px-4 pt-28 sm:px-6">
      <h1 className="font-heading text-2xl font-bold">{str.vault}</h1>
      <p className="muted-t mt-2 text-sm">{str.vaultCardHint}</p>

      <section className="card mt-4 rounded-2xl p-5" aria-label={str.vaultKeysTitle}>
        <h2 className="font-heading mb-3 font-bold">{str.vaultKeysTitle}</h2>
        {items.length === 0 && <p className="muted-t text-sm">{str.vaultNoKeys}</p>}
        <ul className="grid gap-2">
          {items.map((key) => (
            <li
              key={key.id}
              className="flex flex-wrap items-center justify-between gap-2 rounded-xl border px-3 py-2"
              style={{ borderColor: 'var(--border)' }}
            >
              <span className="flex flex-wrap items-center gap-2 text-sm">
                <span dir="ltr">{key.provider} · {key.model}</span>
                <span className="muted-t" dir="ltr">••••{key.key_hint}</span>
                <span className={key.is_active ? '' : 'muted-t'}>
                  {key.is_active ? str.vaultActive : str.vaultDisabled}
                </span>
                <span className="muted-t">{str.vaultWeight}: {key.weight}</span>
                <span className="muted-t">{str.vaultQuota}: {key.quota ?? '—'}</span>
                <span className="muted-t">
                  {str.vaultLastUsed}: {stamp(key.last_used_at)}
                </span>
                {key.cooldown_until && (
                  <span className="muted-t">
                    {str.vaultCooldown}: {stamp(key.cooldown_until)}
                  </span>
                )}
              </span>
              <span className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  disabled={test.isPending}
                  onClick={() => test.mutate(key.provider)}
                  className="transition-ui clickable rounded-lg border px-3 py-1"
                  style={{ borderColor: 'var(--gold)' }}
                >
                  {str.vaultTest}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setRotating(key)
                    setNewSecret('')
                  }}
                  className="transition-ui clickable rounded-lg border px-3 py-1"
                  style={{ borderColor: 'var(--secondary)' }}
                >
                  {str.vaultRotate}
                </button>
                <button
                  type="button"
                  onClick={() => toggle.mutate(key)}
                  className="transition-ui clickable rounded-lg border px-3 py-1"
                  style={{ borderColor: 'var(--secondary)' }}
                >
                  {key.is_active ? str.vaultDisabled : str.vaultActive}
                </button>
                <button
                  type="button"
                  onClick={() => setConfirmDelete(key)}
                  className="transition-ui clickable rounded-lg border px-3 py-1"
                  style={{ borderColor: 'var(--border)' }}
                >
                  {str.vaultDelete}
                </button>
              </span>
            </li>
          ))}
        </ul>
      </section>

      {result && (
        <p role="status" className="card mt-3 rounded-2xl p-4 text-sm">
          {result.ok ? str.vaultTestDone : str.vaultTestFailed} —{' '}
          {result.outcome ? llmOutcomeAr[result.outcome] : ''}
          {result.key_hint ? <span dir="ltr"> · ••••{result.key_hint}</span> : null}
          {result.latency_ms !== null ? <span dir="ltr"> · {result.latency_ms}ms</span> : null}
          {result.skipped.map((skip) => (
            <span key={skip.key_id} className="muted-t mt-1 block">
              {str.vaultSkipReason}: <span dir="ltr">••••{skip.key_hint}</span>{' '}
              {llmOutcomeAr[skip.outcome]}
            </span>
          ))}
          {result.error && <span dir="ltr" className="muted-t mt-1 block">{result.error}</span>}
        </p>
      )}

      <section className="card mt-4 rounded-2xl p-5" aria-label={str.vaultUsageTitle}>
        <h2 className="font-heading mb-3 font-bold">{str.vaultUsageTitle}</h2>
        {rows.length === 0 && <p className="muted-t text-sm">{str.vaultNoUsage}</p>}
        <ul className="grid gap-1 text-sm">
          {rows.map((row) => (
            <li
              key={row.id}
              className="flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-1"
              style={{ borderColor: 'var(--border)' }}
            >
              <span dir="ltr" className="muted-t">{stamp(row.created_at)}</span>
              <span>{llmOutcomeAr[row.outcome] ?? row.outcome}</span>
              <span dir="ltr">{row.provider} · {row.model}</span>
              <span className="muted-t">{row.key_id ? str.vaultKey : '—'}</span>
              <span className="muted-t">{str.vaultTokens}: {row.tokens_in ?? '—'}/{row.tokens_out ?? '—'}</span>
              <span className="muted-t">{str.vaultLatency}: {row.latency_ms ?? '—'}</span>
              {/* Provider diagnostics live here (admin view) and in server logs
                  only — never on lesson/student surfaces. Already redacted. */}
              {row.error && (
                <span dir="ltr" className="muted-t basis-full text-xs">
                  {row.error}
                </span>
              )}
            </li>
          ))}
        </ul>
        {rows.length >= usageLimit && (
          <button
            type="button"
            onClick={() => setUsageLimit((value) => value + 50)}
            className="btn-secondary transition-ui mt-3 rounded-xl px-5 py-2"
          >
            {str.vaultLoadMore}
          </button>
        )}
      </section>

      <Fab label={str.vaultAddKey} icon="plus" expanded onClick={() => setEditing(emptyForm())} />
      {editing && (
        <Modal title={str.vaultAddTitle} onClose={() => setEditing(null)}>
          <form
            className="grid gap-2"
            onSubmit={(e) => {
              e.preventDefault()
              addKey.mutate(editing)
            }}
          >
            <label>
              <span className="mb-1 block text-sm">{str.vaultProvider}</span>
              <select
                value={editing.provider}
                onChange={(e) => setEditing({ ...editing, provider: e.target.value as LlmProvider })}
                className={fieldCls}
                style={fieldStyle}
              >
                {PROVIDERS.map((p) => (
                  <option key={p} value={p}>{p}</option>
                ))}
              </select>
            </label>
            <label>
              <span className="mb-1 block text-sm">{str.vaultModel}</span>
              <input
                required
                dir="ltr"
                value={editing.model}
                onChange={(e) => setEditing({ ...editing, model: e.target.value })}
                className={fieldCls}
                style={fieldStyle}
              />
            </label>
            <label>
              <span className="mb-1 block text-sm">{str.vaultKey}</span>
              <input
                required
                type="password"
                dir="ltr"
                value={editing.api_key}
                onChange={(e) => setEditing({ ...editing, api_key: e.target.value })}
                className={fieldCls}
                style={fieldStyle}
              />
            </label>
            <div className="grid grid-cols-2 gap-2">
              <label>
                <span className="mb-1 block text-sm">{str.vaultWeight}</span>
                <input
                  type="number"
                  min={1}
                  dir="ltr"
                  value={editing.weight}
                  onChange={(e) => setEditing({ ...editing, weight: Number(e.target.value) })}
                  className={fieldCls}
                  style={fieldStyle}
                />
              </label>
              <label>
                <span className="mb-1 block text-sm">{str.vaultQuota}</span>
                <input
                  type="number"
                  min={1}
                  dir="ltr"
                  value={editing.quota}
                  onChange={(e) => setEditing({ ...editing, quota: e.target.value })}
                  className={fieldCls}
                  style={fieldStyle}
                />
              </label>
            </div>
            <button type="submit" className={btnPrimary}>{str.vaultAddKey}</button>
          </form>
        </Modal>
      )}
      {rotating && (
        <Modal title={str.vaultRotateTitle} onClose={() => setRotating(null)}>
          <form
            className="grid gap-2"
            onSubmit={(e) => {
              e.preventDefault()
              rotate.mutate()
            }}
          >
            <label>
              <span className="mb-1 block text-sm">{str.vaultKey}</span>
              <input
                required
                type="password"
                dir="ltr"
                value={newSecret}
                onChange={(e) => setNewSecret(e.target.value)}
                className={fieldCls}
                style={fieldStyle}
              />
            </label>
            <button type="submit" className={btnPrimary}>{str.vaultRotate}</button>
          </form>
        </Modal>
      )}
      {confirmDelete && (
        <ConfirmDialog
          title={str.vaultKeyDeleted}
          message={str.vaultDeleteConfirm}
          confirmLabel={str.vaultDelete}
          busy={remove.isPending}
          onConfirm={() => remove.mutate()}
          onCancel={() => setConfirmDelete(null)}
        />
      )}
    </main>
  )
}
