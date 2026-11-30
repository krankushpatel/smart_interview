interface RuntimeEnv {
  APP_NAME?: string;
  APP_LOGO_PATH?: string;
  APP_FAVICON_PATH?: string;
  API_URL?: string;
  WS_URL?: string;
}

const getEnv = (): RuntimeEnv => {
  if (typeof window === 'undefined') return {};
  return (window as unknown as { __ENV__?: RuntimeEnv }).__ENV__ ?? {};
};

const isLocalHost = (): boolean => {
  if (typeof window === 'undefined') return true;
  const h = window.location.hostname;
  return h === 'localhost' || h === '127.0.0.1';
};

export const environment = {
  get appName(): string {
    return getEnv().APP_NAME || 'Interview Platform';
  },
  get logoPath(): string {
    return getEnv().APP_LOGO_PATH || 'assets/brand/Interviewer.png';
  },
  get faviconPath(): string {
    return getEnv().APP_FAVICON_PATH || 'assets/brand/Interviewer.png';
  },
  get apiUrl(): string {
    // When accessed from phone/ngrok/external domain, use same-origin so proxy/tunnel handles API calls seamlessly
    if (typeof window !== 'undefined' && !isLocalHost()) {
      return window.location.origin;
    }
    return getEnv().API_URL || 'http://localhost:7500';
  },
  get wsUrl(): string {
    if (typeof window !== 'undefined' && !isLocalHost()) {
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      return `${proto}//${window.location.host}`;
    }
    return getEnv().WS_URL || 'ws://localhost:7500';
  },
};
