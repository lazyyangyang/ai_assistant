// Compatibility exports for existing JD consumers.
export { submitChatRun as submitJDRun, getChatRun as getJDRun, getLatestChatRun as getLatestJDRun,
  cancelChatRun as cancelJDRun, observeChatRun as observeJDRun, getSucceededJDResult } from './chatRuns'
export type { ChatRun as JDRun, ChatRunRequest as JDRunRequest } from './chatRuns'
import { rememberedChatSession, rememberChatSession } from './chatRuns'
export const rememberedJDSession = () => rememberedChatSession('jd')
export const rememberJDSession = (id: string | null) => rememberChatSession('jd', id)
