import { useChatRun } from './useChatRun'
import type { JDStructuredResult } from '@/types/chat'

export function useJDRun(enabled: boolean, sessionId: string | null,
  onSession: (id: string) => void, onStructured?: (data: JDStructuredResult) => void) {
  return useChatRun({ enabled, agentType: 'jd', sessionId, onSession, onStructured })
}
