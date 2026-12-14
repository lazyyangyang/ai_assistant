import { useResumeSelection } from '@/hooks/useResumeSelection'
import { useSyncExternalStore } from 'react'
import { authSession } from '@/lib/authSession'
import { useResumesData } from '@/hooks/useResumesData'
import { loadSavedJdResult } from '@/lib/jdStorage'

export function useInterviewPage() {
  const { resumes, loaded, error: syncError, refresh } = useResumesData()
  const { selectedResumeId, setSelectedResumeId } = useResumeSelection(resumes, loaded)
  useSyncExternalStore(authSession.subscribe, authSession.getSnapshot)
  const savedJdContext = loadSavedJdResult()



  return {
    resumesLoaded: loaded,
    resumes,
    syncError,
    refresh,
    selectedResumeId,
    setSelectedResumeId,
    savedJdContext,
  }
}
