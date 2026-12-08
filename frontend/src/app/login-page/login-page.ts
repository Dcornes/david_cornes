import { Component, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';

/** Signing in to the trading screen: a password and the 6-digit code from an authenticator app. */
@Component({
  imports: [FormsModule, RouterLink],
  selector: 'app-login-page',
  template: `
    <main class="page login">
      <h1><a routerLink="/">David Cornes</a></h1>
      <form (ngSubmit)="submit()">
        <label>Password <input type="password" name="password" autocomplete="current-password" required [(ngModel)]="password" /></label>
        <label>Authenticator code
          <input name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" maxlength="6" required [(ngModel)]="code" />
        </label>
        <button type="submit" [disabled]="busy()">Sign in</button>
        @if (error()) {
          <p class="error" role="alert">{{ error() }}</p>
        }
      </form>
    </main>
  `,
  styles: `
    .login { max-width: 22rem; margin: 4rem auto; padding: 0 1rem; }
    .login h1 a { color: inherit; text-decoration: none; }
    form { display: grid; gap: 0.75rem; }
    label { display: grid; gap: 0.25rem; }
    input { padding: 0.4rem 0.5rem; font: inherit; }
    button { padding: 0.5rem; font: inherit; cursor: pointer; }
    .error { color: #e34948; margin: 0; }
  `,
})
export class LoginPage {
  private readonly router = inject(Router);
  private readonly route = inject(ActivatedRoute);
  protected password = '';
  protected code = '';
  protected readonly busy = signal(false);
  protected readonly error = signal('');

  protected async submit(): Promise<void> {
    this.busy.set(true);
    this.error.set('');
    const response = await fetch('/api/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password: this.password, code: this.code.trim() }),
    }).catch(() => null);
    this.busy.set(false);
    this.code = '';
    if (response?.ok) {
      this.password = '';
      const next = this.route.snapshot.queryParamMap.get('next') ?? '/trading';
      await this.router.navigateByUrl(next.startsWith('/') && !next.startsWith('//') ? next : '/trading');
      return;
    }
    const detail = response ? ((await response.json().catch(() => ({}))) as { detail?: string }).detail : undefined;
    this.error.set(detail ?? "Couldn't reach the server");
  }
}
