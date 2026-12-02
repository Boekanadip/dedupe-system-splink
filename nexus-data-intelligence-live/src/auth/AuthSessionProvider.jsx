import { useEffect } from 'react'
import { setAccessToken } from '../services/authSession'
import { supabaseAuth } from './supabaseAuth'

export default function AuthSessionProvider({ children }) {
  useEffect(() => {
    if (!supabaseAuth) {
      setAccessToken(null)
      return undefined
    }

    let active = true
    const { data: { subscription } } = supabaseAuth.auth.onAuthStateChange(
      (_event, session) => {
        if (active) setAccessToken(session?.access_token)
      },
    )

    supabaseAuth.auth.getSession()
      .then(({ data, error }) => {
        if (!active) return
        if (error) {
          setAccessToken(null)
          console.error('Could not restore the Nexus session.', error)
          return
        }
        setAccessToken(data.session?.access_token)
      })
      .catch((error) => {
        if (!active) return
        setAccessToken(null)
        console.error('Could not restore the Nexus session.', error)
      })

    return () => {
      active = false
      subscription.unsubscribe()
      setAccessToken(null)
    }
  }, [])

  return children
}
