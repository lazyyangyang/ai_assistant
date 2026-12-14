import { useOperationGuard } from '@/hooks/useOperationGuard'
import { useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { apiGetChatSessions } from '@/lib/api'
import type { InterviewFeedback } from '@/types/chat'
import axios from 'axios'
import { readInterviewReport, type ProjectReportResponse } from '@/lib/interviewApi'

export function useInterviewEndPage() {
  const begin = useOperationGuard()
  const { sessionId } = useParams<{ sessionId: string }>()
  const navigate = useNavigate()
  const [loading, setLoading] = useState(!!sessionId)
  const [feedback, setFeedback] = useState<InterviewFeedback | null>(null)
  const [rawFeedback, setRawFeedback] = useState<string | null>(null)
  const [projectReport, setProjectReport] = useState<ProjectReportResponse | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!sessionId) return

    const operation = begin()
    void (async () => {
      try {
        const report = await readInterviewReport(sessionId, operation.signal)
        if (operation.current()) setProjectReport(report)
        return null
      } catch (err) {
        if (!axios.isAxiosError(err) || err.response?.status !== 404) throw err
        return apiGetChatSessions({ signal: operation.signal })
      }
    })()
      .then((list) => {
        if (!operation.current() || !list) return
        const session = list.find((s) => s.id === sessionId)
        if (!session?.feedback) return

        setRawFeedback(session.feedback)
        try {
          setFeedback(JSON.parse(session.feedback) as InterviewFeedback)
        } catch {
          setFeedback(null)
        }
      })
      .catch(err => { if (operation.current()) setError(String(err)) })
      .finally(() => { if (operation.current()) setLoading(false); operation.release() })
  }, [sessionId, begin])

  const overallScore = useMemo(() => {
    if (!feedback) return null
    const v = feedback.overallScore
    return typeof v === 'number' ? v : null
  }, [feedback])

  const goBackToInterview = () => {
    navigate('/interview')
  }

  return {
    loading,
    feedback,
    rawFeedback,
    projectReport,
    error,
    overallScore,
    goBackToInterview,
  }
}
