import { Injectable, signal } from '@angular/core';
import { Subject } from 'rxjs';

@Injectable({ providedIn: 'root' })
export class RefreshService {
  private readonly refreshSubject = new Subject<void>();
  readonly refresh$ = this.refreshSubject.asObservable();
  readonly isRefreshing = signal(false);

  trigger(): void {
    this.refreshSubject.next();
  }

  setRefreshing(loading: boolean): void {
    this.isRefreshing.set(loading);
  }
}
