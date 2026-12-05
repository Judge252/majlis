import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError } from '../api/client'
import { api } from '../api/http'
import type { CaptionsOut, CaptionSegmentOut, LessonOut } from '../api/types'
import { localizeDetail, str, transcriptionErrorAr, transcriptionStatusAr } from '../i18n'
import { useToast } from './Toast'

type Row = { start: number; end: number; text: string }

const toRows = (segments: CaptionSegmentOut[]): Row[] =>
  segments.map((s) => ({ start: s.start_ms / 1000, end: s.end_ms / 1000, text: s.text }))

const toSegments = (rows: Row[]): CaptionSegmentOut[] =>
  rows.map((r) => ({
    start_ms: Math.max(0, Math.round(r.start * 1000)),
    end_ms: Math.max(0, Math.round(r.end * 1000)),
    text: r.text.trim(),
  }))

/** Writer-only transcription panel: job status, retry and caption editing. */
export function CaptionEditor({ lesson }: { lesson: LessonOut }) {
  const qc = useQueryClient()
  const { toast } = useToast()
  const lessonId = lesson.id
  const list = useQuery({
    queryKey: ['captions-manage', lessonId],
    queryFn: () => api.get<CaptionsOut>(`/lessons/${lessonId}/captions`),
    enabled: lesson.transcription_status === 'ready',
    retry: false,
  })
  const [rows, setRows] = useState<Row[]>([])
  useEffect(() => {
    setRows(toRows(list.data?.segments ?? []))
  }, [list.data])

  const retry = useMutation({
    mutationFn: () => api.post<LessonOut>(`/lessons/${lessonId}/transcription/retry`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['lesson-manage', lessonId] }),
    onError: (e) => toast(e instanceof ApiError ? localizeDetail(e.detail) : str.transcriptionFailed),
  })
  const save = useMutation({
    mutationFn: (segments: CaptionSegmentOut[]) =>
      api.put<CaptionsOut>(`/lessons/${lessonId}/captions`, { segments }),
    onSuccess: () => {
      toast(str.captionsSaved)
      qc.invalidateQueries({ queryKey: ['captions-manage', lessonId] })
      qc.invalidateQueries({ queryKey: ['lesson-manage', lessonId] })
    },
    onError: (e) => toast(e instanceof ApiError ? localizeDetail(e.detail) : str.captionSave),
  })

  if (lesson.transcription_status === 'failed') {
    return (
      <div className="rounded-xl border p-3" style={{ borderColor: 'var(--secondary)' }}>
        <p className="text-sm" role="alert">
          {str.transcriptionFailed}: {transcriptionErrorAr(lesson.transcription_error)}
        </p>
        <button
          type="button"
          className="transition-ui clickable mt-2 rounded-lg border px-4 py-1.5 text-sm"
          style={{ borderColor: 'var(--secondary)' }}
          disabled={retry.isPending}
          onClick={() => retry.mutate()}
        >
          {str.retryTranscription}
        </button>
      </div>
    )
  }
  if (lesson.transcription_status !== 'ready') {
    return (
      <p className="muted-t text-sm" data-testid="transcription-status">
        {transcriptionStatusAr(lesson.transcription_status)}
      </p>
    )
  }

  const update = (index: number, patch: Partial<Row>) =>
    setRows((current) => current.map((row, i) => (i === index ? { ...row, ...patch } : row)))

  return (
    <div className="grid gap-2">
      <p className="muted-t text-sm">{str.captionEditorHint}</p>
      {rows.map((row, index) => (
        <div className="grid gap-2 rounded-xl border p-2" key={index} style={{ borderColor: 'var(--border)' }}>
          <div className="flex flex-wrap items-end gap-2">
            <label className="text-xs">
              <span className="mb-1 block">{str.captionStart}</span>
              <input
                type="number"
                min={0}
                step={0.1}
                dir="ltr"
                className="w-24 rounded-lg border px-2 py-1"
                style={{ borderColor: 'var(--border)' }}
                aria-label={`${str.captionStart} ${index + 1}`}
                value={row.start}
                onChange={(e) => update(index, { start: Number(e.target.value) })}
              />
            </label>
            <label className="text-xs">
              <span className="mb-1 block">{str.captionEnd}</span>
              <input
                type="number"
                min={0}
                step={0.1}
                dir="ltr"
                className="w-24 rounded-lg border px-2 py-1"
                style={{ borderColor: 'var(--border)' }}
                aria-label={`${str.captionEnd} ${index + 1}`}
                value={row.end}
                onChange={(e) => update(index, { end: Number(e.target.value) })}
              />
            </label>
            <button
              type="button"
              className="transition-ui clickable ms-auto rounded-lg border px-3 py-1 text-xs"
              style={{ borderColor: 'var(--secondary)' }}
              aria-label={`${str.captionRemove} ${index + 1}`}
              onClick={() => setRows((current) => current.filter((_, i) => i !== index))}
            >
              {str.captionRemove}
            </button>
          </div>
          <textarea
            rows={2}
            dir="rtl"
            className="w-full rounded-lg border px-2 py-1 text-sm"
            style={{ borderColor: 'var(--border)' }}
            aria-label={`${str.captionsLabel} ${index + 1}`}
            value={row.text}
            onChange={(e) => update(index, { text: e.target.value })}
          />
        </div>
      ))}
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          className="transition-ui clickable rounded-xl border px-4 py-1.5 text-sm"
          style={{ borderColor: 'var(--border)' }}
          onClick={() => setRows((current) => [...current, { start: 0, end: 1, text: '' }])}
        >
          {str.captionAdd}
        </button>
        <button
          type="button"
          className="btn-primary transition-ui clickable rounded-xl px-4 py-1.5 text-sm"
          disabled={save.isPending}
          onClick={() => save.mutate(toSegments(rows))}
        >
          {str.captionSave}
        </button>
      </div>
    </div>
  )
}
