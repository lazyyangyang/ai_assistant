import { useEffect, useState, useSyncExternalStore } from 'react'
import { authSession } from '@/lib/authSession'
import { getInterviewCapabilities } from '@/lib/interviewApi'

/** The project start action stays unavailable until the preparation workflow ships. */
export function InterviewModeNotice() {
  const { epoch, requestGeneration, phase } = useSyncExternalStore(authSession.subscribe, authSession.getSnapshot)
  const [result, setResult] = useState<{ epoch: number; generation: number; reason: string } | null>(null)
  useEffect(() => {
    if (phase !== 'authenticated') return
    const controller = new AbortController()
    const identity = authSession.captureIdentity()
    const current = () => !controller.signal.aborted && authSession.isCurrent(identity)
    void getInterviewCapabilities(controller.signal).then(caps => {
      if (current()) setResult({ epoch, generation: requestGeneration, reason: caps.reason })
    }).catch(() => {
      if (current()) setResult({ epoch, generation: requestGeneration, reason: '暂时无法查询资料面试状态，请稍后重新进入页面' })
    })
    return () => controller.abort()
  }, [epoch, requestGeneration, phase])
  const reason = phase === 'authenticated' && result?.epoch === epoch && result.generation === requestGeneration
    ? result.reason : '正在查询资料面试状态…'
  return (
    <div className="space-y-1 text-sm">
      <p>当前模式：普通面试</p>
      <p className="text-muted-foreground" role="status">项目资料面试：{reason}</p>
    </div>
  )
}
