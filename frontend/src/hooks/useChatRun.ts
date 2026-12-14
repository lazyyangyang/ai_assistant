import { useCallback, useEffect, useRef, useState } from 'react'
import { authSession } from '@/lib/authSession'
import { apiGetChatSessionMessages } from '@/lib/api'
import { cancelChatRun, getLatestChatRun, observeChatRun, getSucceededJDResult, submitChatRun, type ChatRun } from '@/lib/chatRuns'
import type { AttachmentTurn, ChatMessage, JDStructuredResult } from '@/types/chat'

interface Options {
  enabled?: boolean
  agentType: 'jd' | 'resume' | 'interview'
  sessionId: string | null
  onSession: (id: string) => void
  onStructured?: (data: JDStructuredResult) => void
  resumeId?: string | null
  jdContext?: JDStructuredResult | null
  systemGreeting?: string
}
export function useChatRun({ enabled = true, agentType, sessionId, onSession, onStructured,
  resumeId, jdContext, systemGreeting }: Options) {
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [isLoading, setLoading] = useState(false)
  const [runStatus, setStatus] = useState('')
  const [mode, setMode] = useState<'followup' | 'update'>('followup')
  const [observationVersion, setObservationVersion] = useState(0)
  const observerControllerRef = useRef<AbortController | null>(null)
  const activeRunIdRef = useRef<string | null>(null)
  const callbacksRef = useRef({ onSession, onStructured })
  useEffect(() => { callbacksRef.current = { onSession, onStructured } })

  const observe = useCallback(async (run: ChatRun, abortController: AbortController) => {
    const identity = authSession.captureIdentity()
    const isObservationCurrent = () => !abortController.signal.aborted && authSession.isCurrent(identity)
    activeRunIdRef.current = run.id
    const history = await apiGetChatSessionMessages(run.session_id, { signal: abortController.signal })
    if (!isObservationCurrent()) return
    setMessages(history.map(m => ({ id: m.id, role: m.role, content: m.content, attachments: m.attachments,
      generationStatus: m.generation_status, createdAt: Date.parse(m.created_at) })))
    const assistantId = run.assistant_message_id
    const userMessage = history[history.findIndex(m => m.id === assistantId) - 1]
    return await observeChatRun(run.id, abortController.signal, state => {
      if (!isObservationCurrent()) return
      setMessages(previous => previous.map(m => m.id === assistantId ? { ...m, content: state.result_text, generationStatus: state.status } : m))
      setStatus(state.cancel_requested && state.status === 'running' ? '取消中' :
        ({ queued: '等待执行', running: state.phase === 'structured' ? '提取结构化结果' : state.phase === 'feedback' ? '生成面试评价' : '正在生成',
          succeeded: '已完成', cancelled: '已取消', interrupted: '已中断，可重新生成',
          failed: state.phase === 'structured' ? '分析已完成，结构化提取失败' : '生成失败，可重新生成' }[state.status] ?? state.status))
      const structured = agentType === 'jd' ? getSucceededJDResult(state) : null
      if (agentType === 'jd' && structured) callbacksRef.current.onStructured?.(structured)
    }, sources => {
      if (isObservationCurrent() && userMessage?.role === 'user')
        setMessages(prev => prev.map(m => m.id === userMessage.id ? { ...m, attachments: sources } : m))
    })
  }, [agentType])

  useEffect(() => {
    if (!enabled || !sessionId || observerControllerRef.current) return
    const abortController = new AbortController()
    observerControllerRef.current = abortController
    setLoading(true)
    getLatestChatRun(sessionId, abortController.signal).then(run => run && observe(run, abortController))
      .catch(() => { if (!abortController.signal.aborted) setStatus('连接中断，请重新选择会话恢复') })
      .finally(() => { if (observerControllerRef.current === abortController) { observerControllerRef.current = null; setLoading(false) } })
    // Session changes detach the observer; the server task continues.
    return () => { abortController.abort(); if (observerControllerRef.current === abortController) observerControllerRef.current = null }
  }, [enabled, sessionId, observe, observationVersion])

  useEffect(() => {
    const identity = enabled && authSession.canRequest() ? authSession.captureIdentity() : null
    const unsubscribe = authSession.subscribe(() => {
      if (identity && !authSession.isCurrent(identity)) {
        observerControllerRef.current?.abort()
        setMessages([])
        setStatus('')
      }
    })
    return () => { unsubscribe(); observerControllerRef.current?.abort() }
  }, [enabled])

  const sendMessage = async (content: string, turn?: AttachmentTurn, endInterview = false) => {
    if (observerControllerRef.current || (!content.trim() && !turn) || !authSession.canRequest()) {
      if (turn) throw new Error('当前无法提交附件任务')
      return
    }
    const identity = authSession.captureIdentity()
    const abortController = new AbortController()
    observerControllerRef.current = abortController
    setLoading(true)
    activeRunIdRef.current = null
    setStatus('提交中')
    const request = { agent_type: agentType, resume_id: sessionId ? undefined : resumeId ?? undefined, jd_context: jdContext ?? undefined, end_interview: endInterview, client_request_id: crypto.randomUUID(), ...turn, content, session_id: sessionId ?? undefined, mode: sessionId ? (agentType === 'jd' ? mode : 'followup' as const) : 'new' as const }
    try {
      let run: ChatRun
      try { run = await submitChatRun(request, abortController.signal) }
      catch (error) {
        if (abortController.signal.aborted) throw error
        run = await submitChatRun(request, abortController.signal)
      }
      if (!authSession.isCurrent(identity) || abortController.signal.aborted) return
      callbacksRef.current.onSession(run.session_id)
      const final = await observe(run, abortController)
      if (turn && final?.status !== 'succeeded') throw new Error('附件任务未完成，请查看会话状态')
      return final
    } catch (error) {
      if (!abortController.signal.aborted && authSession.isCurrent(identity)) setStatus('请求未完成，请选择会话查看状态')
      if (turn) throw error
    } finally {
      if (observerControllerRef.current === abortController) { observerControllerRef.current = null; setLoading(false) }
    }
  }
  const stopGeneration = async () => {
    if (!activeRunIdRef.current || !authSession.canRequest()) return
    const identity = authSession.captureIdentity()
    setStatus('取消中')
    try { await cancelChatRun(activeRunIdRef.current) }
    catch { if (authSession.isCurrent(identity)) setStatus('取消未确认，请重试') }
  }
  const resetMessages = useCallback(() => {
    observerControllerRef.current?.abort()
    observerControllerRef.current = null
    activeRunIdRef.current = null
    setLoading(false)
    setMessages(systemGreeting ? [{ id: 'greeting', role: 'assistant', content: systemGreeting, createdAt: Date.now() }] : [])
    setStatus('')
    // Selecting an existing session restarts observation; an empty page needs no observer.
    if (sessionId) setObservationVersion(value => value + 1)
  }, [sessionId, systemGreeting])
  return { messages, isLoading, sendMessage, stopGeneration, replaceMessages: setMessages, resetMessages, runStatus, mode, setMode }
}
