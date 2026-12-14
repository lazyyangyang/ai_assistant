import { beforeEach, expect, it, vi } from 'vitest'
import { draftKey, loadInterviewDraft, saveInterviewDraft, type InterviewDraft } from './interviewDraft'

const draft: InterviewDraft = { schema: 1, resumeId: 'r', selected: { a: 1 }, accepted: {}, jd: null, pending: null }
beforeEach(() => { sessionStorage.clear(); vi.restoreAllMocks() })
it('isolates drafts by authentication session and clears only the selected identity', () => {
  saveInterviewDraft(draftKey('A'), draft)
  expect(loadInterviewDraft(draftKey('B'))).toBeNull()
  saveInterviewDraft(draftKey('B'), { ...draft, resumeId: 'other' })
  saveInterviewDraft(draftKey('A'), null)
  expect(loadInterviewDraft(draftKey('B'))?.resumeId).toBe('other')
  expect(loadInterviewDraft(draftKey('A'))).toBeNull()
})
it('rejects corrupt drafts and handles unavailable storage without throwing', () => {
  sessionStorage.setItem('key', JSON.stringify({ ...draft, selected: { a: -1 } }))
  expect(loadInterviewDraft('key')).toBeNull()
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('quota') })
  expect(saveInterviewDraft('key', draft)).toBe(false)
})
