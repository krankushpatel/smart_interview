export interface DisplayEnvironmentSnapshot {
  isMobile: boolean;
  isSecureContext: boolean;
  hasIsExtendedApi: boolean;
  isExtended: boolean | null;
  screenCount?: number | null;
  screenAvailLeft?: number | null;
  screenAvailTop?: number | null;
  screenWidth?: number | null;
  screenHeight?: number | null;
  windowScreenX?: number | null;
  windowScreenY?: number | null;
}

export type MultiScreenReason =
  | 'none'
  | 'extended_display'
  | 'multiple_screen_details'
  | 'secondary_window_bounds'
  | 'insecure_context'
  | 'unsupported_browser'
  | 'mobile_skipped';

export interface MultiScreenCheckResult {
  supported: boolean;
  multiScreenDetected: boolean;
  reason: MultiScreenReason;
  message: string;
}

function isFiniteNum(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

/**
 * Detect whether window/screen coordinates place the browser outside the primary
 * monitor without false-triggering on OS taskbars or maximized border offsets (-8px..-16px).
 */
export function isSecondaryWindowPlacement(snap: DisplayEnvironmentSnapshot): boolean {
  const availLeft = isFiniteNum(snap.screenAvailLeft) ? snap.screenAvailLeft : 0;
  const availTop = isFiniteNum(snap.screenAvailTop) ? snap.screenAvailTop : 0;

  // Taskbars sit well under 220px; an external display shifts availLeft/availTop by full monitor dimensions.
  if (Math.abs(availLeft) >= 320 || Math.abs(availTop) >= 320) {
    return true;
  }

  const width = isFiniteNum(snap.screenWidth) ? snap.screenWidth : 0;
  const height = isFiniteNum(snap.screenHeight) ? snap.screenHeight : 0;
  const winX = snap.windowScreenX;
  const winY = snap.windowScreenY;

  if (width >= 640 && isFiniteNum(winX)) {
    if (winX < availLeft - 150 || winX >= availLeft + width) {
      return true;
    }
  }
  if (height >= 480 && isFiniteNum(winY)) {
    if (winY < availTop - 150 || winY >= availTop + height) {
      return true;
    }
  }
  return false;
}

/** Pure evaluator for Web Portal multi-display / external-screen detection. */
export function evaluateDisplayEnvironment(snap: DisplayEnvironmentSnapshot): MultiScreenCheckResult {
  if (snap.isMobile) {
    return {
      supported: true,
      multiScreenDetected: false,
      reason: 'mobile_skipped',
      message: '',
    };
  }

  if (snap.isExtended === true) {
    return {
      supported: true,
      multiScreenDetected: true,
      reason: 'extended_display',
      message:
        'External or secondary display detected. Please disconnect all extra monitors, TVs, or extended displays and keep only one screen connected.',
    };
  }

  if (isFiniteNum(snap.screenCount) && snap.screenCount > 1) {
    return {
      supported: true,
      multiScreenDetected: true,
      reason: 'multiple_screen_details',
      message: `Multiple connected displays detected (${snap.screenCount} screens). Disconnect extra monitors and keep only one screen active.`,
    };
  }

  if (isSecondaryWindowPlacement(snap)) {
    return {
      supported: snap.hasIsExtendedApi,
      multiScreenDetected: true,
      reason: 'secondary_window_bounds',
      message:
        'Exam window appears positioned on a secondary display. Move Chrome to your primary screen and disconnect all extra displays.',
    };
  }

  if (!snap.isSecureContext) {
    return {
      supported: false,
      multiScreenDetected: false,
      reason: 'insecure_context',
      message:
        'Open the Web Portal over HTTPS (or localhost) in Google Chrome or Microsoft Edge so multi-screen proctoring stays enabled.',
    };
  }

  if (!snap.hasIsExtendedApi) {
    return {
      supported: false,
      multiScreenDetected: false,
      reason: 'unsupported_browser',
      message:
        'Please use Google Chrome or Microsoft Edge (desktop) for Web Portal exams so external display monitoring stays active.',
    };
  }

  return {
    supported: true,
    multiScreenDetected: false,
    reason: 'none',
    message: '',
  };
}

/** Read current browser display geometry and Screen.isExtended state safely. */
export function collectDisplaySnapshot(
  isMobile: boolean,
  screenCount: number | null = null,
): DisplayEnvironmentSnapshot {
  if (typeof window === 'undefined' || typeof window.screen === 'undefined') {
    return {
      isMobile,
      isSecureContext: true,
      hasIsExtendedApi: false,
      isExtended: null,
      screenCount,
    };
  }
  const scr = window.screen as Screen & {
    isExtended?: boolean;
    availLeft?: number;
    availTop?: number;
  };
  const hasIsExtended = typeof scr.isExtended === 'boolean';
  return {
    isMobile,
    isSecureContext: Boolean((window as Window & { isSecureContext?: boolean }).isSecureContext ?? true),
    hasIsExtendedApi: hasIsExtended,
    isExtended: hasIsExtended ? Boolean(scr.isExtended) : null,
    screenCount,
    screenAvailLeft: typeof scr.availLeft === 'number' ? scr.availLeft : null,
    screenAvailTop: typeof scr.availTop === 'number' ? scr.availTop : null,
    screenWidth: typeof scr.width === 'number' ? scr.width : null,
    screenHeight: typeof scr.height === 'number' ? scr.height : null,
    windowScreenX: typeof window.screenX === 'number' ? window.screenX : null,
    windowScreenY: typeof window.screenY === 'number' ? window.screenY : null,
  };
}

/**
 * Inspect connected displays for Web Portal proctoring without forcing an unrequested
 * permission prompt; if Window Management permission is already granted, include exact screen count.
 */
export async function inspectBrowserDisplays(isMobile: boolean): Promise<MultiScreenCheckResult> {
  if (isMobile) {
    return evaluateDisplayEnvironment(collectDisplaySnapshot(true));
  }

  let screenCount: number | null = null;
  if (typeof window !== 'undefined' && typeof (window as unknown as { getScreenDetails?: unknown }).getScreenDetails === 'function') {
    try {
      const perms = (navigator as Navigator & {
        permissions?: { query?: (desc: { name: string }) => Promise<{ state?: string }> };
      }).permissions;
      const permStatus = perms?.query ? await perms.query({ name: 'window-management' }) : null;
      if (permStatus?.state === 'granted') {
        const details = await (window as unknown as {
          getScreenDetails: () => Promise<{ screens?: unknown[] }>;
        }).getScreenDetails();
        if (Array.isArray(details?.screens)) {
          screenCount = details.screens.length;
        }
      }
    } catch {
      screenCount = null;
    }
  }

  return evaluateDisplayEnvironment(collectDisplaySnapshot(false, screenCount));
}
