import { inject } from '@angular/core';
import { CanActivateFn, Router } from '@angular/router';
import { AuthService, UserRole } from '../services/auth.service';

export function roleGuard(allowedRoles: UserRole[]): CanActivateFn {
  return async () => {
    const auth = inject(AuthService);
    const router = inject(Router);

    if (!auth.isLoggedIn()) {
      return router.createUrlTree(['/login']);
    }

    const valid = await auth.verifyWithServer();
    if (!valid) {
      return router.createUrlTree(['/login']);
    }

    const role = auth.getRole();
    if (!role || !allowedRoles.includes(role)) {
      return router.createUrlTree([auth.getHomeRoute()]);
    }

    return true;
  };
}

export const guestGuard: CanActivateFn = () => {
  const auth = inject(AuthService);
  const router = inject(Router);

  if (auth.isLoggedIn() && auth.getRole()) {
    return router.createUrlTree([auth.getHomeRoute()]);
  }
  return true;
};
