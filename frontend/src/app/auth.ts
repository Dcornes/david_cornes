import { inject } from '@angular/core';
import { Router, UrlTree } from '@angular/router';

/** Whether signing in is needed here (only on the live site), and whether this browser is. */
export interface SignIn {
  required: boolean;
  configured: boolean;
  signed_in: boolean;
}

/** Ask the backend (see backend/app/auth.py). A server without sign-in routes needs none. */
export async function signInState(): Promise<SignIn> {
  const response = await fetch('/api/auth/me', { cache: 'no-store' }).catch(() => null);
  if (!response?.ok) {
    return { required: false, configured: false, signed_in: true };
  }
  return response.json();
}

/** A route guard: off to /login (and back afterwards) when signing in is needed. */
export async function signedIn(): Promise<boolean | UrlTree> {
  const router = inject(Router);
  const state = await signInState();
  return state.signed_in || router.createUrlTree(['/login'], { queryParams: { next: router.getCurrentNavigation()?.extractedUrl.toString() ?? '/trading' } });
}

export async function signOut(): Promise<void> {
  await fetch('/api/auth/logout', { method: 'POST' }).catch(() => null);
}
