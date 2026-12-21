"""Self-hosted Zoom Meeting SDK Web runner page generator for bot-worker."""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any, Dict, Optional


def resolve_zoom_sdk_dist_dir() -> Optional[Path]:
    """Locate bundled @zoom/meetingsdk dist directory for local self-hosted serving."""
    backend_dir = Path(__file__).resolve().parents[2]
    repo_root = Path(__file__).resolve().parents[3]
    for candidate in (
        backend_dir / "vendor" / "zoom-sdk" / "node_modules" / "@zoom" / "meetingsdk" / "dist",
        backend_dir / "static" / "zoom-sdk",
        repo_root / "frontend" / "node_modules" / "@zoom" / "meetingsdk" / "dist",
    ):
        if candidate.exists() and (candidate / "zoom-meeting-6.10.5.min.js").exists():
            return candidate
    return None


def _safe_inline_json(payload: Dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=True)
    return (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
    )


def build_zoom_sdk_bot_html(
    *,
    meeting_number: str,
    passcode: str,
    signature: str,
    sdk_key: str,
    bot_name: str,
    role: int = 0,
    zak: str = "",
    use_local_lib: bool = True,
) -> str:
    """Render an internal HTML page hosting Zoom Meeting SDK Client View + automation bridge."""
    lib_base = "/zoom-sdk-lib" if use_local_lib else "https://source.zoom.us/6.10.5"
    config = {
        "meetingNumber": str(meeting_number or "").strip(),
        "passWord": str(passcode or ""),
        "signature": str(signature or "").strip(),
        "sdkKey": str(sdk_key or "").strip(),
        "userName": str(bot_name or "Interviewer").strip() or "Interviewer",
        "userEmail": "",
        "zak": str(zak or "").strip(),
        "role": 1 if role == 1 else 0,
        "jsLibUrl": f"{lib_base}/lib",
        "useLocalLib": bool(use_local_lib),
    }
    cfg_json = _safe_inline_json(config)
    safe_title = html.escape(f"Interview Host — Zoom Meeting {config['meetingNumber']}")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{safe_title}</title>
  <link type="text/css" rel="stylesheet" href="{lib_base}/ui/zoom-meetingsdk.css" />
  <style>
    html, body {{
      margin: 0;
      padding: 0;
      width: 100%;
      height: 100%;
      overflow: hidden;
      background: #0f172a;
      color: #f8fafc;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    }}
    #zmmtg-root {{
      width: 100vw;
      height: 100vh;
    }}
    #ai-zoom-sdk-status {{
      position: fixed;
      top: 10px;
      right: 12px;
      z-index: 2147483000;
      background: rgba(15, 23, 42, 0.85);
      color: #cbd5e1;
      border: 1px solid rgba(148, 163, 184, 0.35);
      border-radius: 9999px;
      padding: 4px 10px;
      font-size: 11px;
      pointer-events: none;
    }}
  </style>
</head>
<body>
  <div id="zmmtg-root"></div>
  <div id="aria-notify-area"></div>
  <div id="ai-zoom-sdk-status">Initializing Zoom Meeting SDK...</div>

  <script id="zoom-sdk-bot-config" type="application/json">{cfg_json}</script>
  <script src="{lib_base}/lib/vendor/react.min.js"></script>
  <script src="{lib_base}/lib/vendor/react-dom.min.js"></script>
  <script src="{lib_base}/lib/vendor/redux.min.js"></script>
  <script src="{lib_base}/lib/vendor/redux-thunk.min.js"></script>
  <script src="{lib_base}/lib/vendor/lodash.min.js"></script>
  <script src="{lib_base}/zoom-meeting-6.10.5.min.js"></script>

  <script>
    (function () {{
      const statusBadge = document.getElementById("ai-zoom-sdk-status");
      function setBadge(text) {{
        if (statusBadge) statusBadge.textContent = text;
      }}

      let cfg = {{}};
      try {{
        cfg = JSON.parse(document.getElementById("zoom-sdk-bot-config").textContent || "{{}}");
      }} catch (e) {{
        cfg = {{}};
      }}

      const state = {{
        sdkReady: false,
        joined: false,
        wasJoined: false,
        disconnected: false,
        waitingRoom: false,
        hostEnded: false,
        removed: false,
        meetingStatus: 0,
        attendeesCount: 0,
        attendees: [],
        botUserId: 0,
        blockedReason: "",
        lastError: null,
        incomingChats: [],
        chatSeq: 0,
        seenMsgIds: new Set(),
        recentSentTexts: [],
        lastAttendeePollAt: 0,
        audioJoined: false,
      }};

      function classifyError(err) {{
        const code = Number(err && err.errorCode);
        const msg = String(
          (err && (err.errorMessage || err.reason || err.result)) || ""
        ).trim();
        const lower = msg.toLowerCase();
        if (
          lower.includes("published on zoom marketplace") ||
          lower.includes("cross_join") ||
          lower.includes("external zoom account")
        ) {{
          return "cross_account_restricted";
        }}
        if (lower.includes("recaptcha")) return "captcha_blocked";
        if (code === 3008 || lower.includes("not started")) return "meeting_not_started";
        if (code === 3000 || lower.includes("another meeting") || lower.includes("already has other meetings")) {{
          return "another_meeting_running";
        }}
        if (code === 3004 || lower.includes("wrong_pass") || lower.includes("passcode")) {{
          return "wrong_passcode";
        }}
        if (code === 3001 || lower.includes("not exist") || lower.includes("invalid meeting")) {{
          return "meeting_not_found";
        }}
        if (lower.includes("signature") || lower.includes("zak") || lower.includes("token error")) {{
          return "invalid_sdk_credentials";
        }}
        if (lower.includes("ended")) {{
          state.hostEnded = true;
          return "meeting_ended";
        }}
        return msg || (Number.isFinite(code) ? ("zoom_sdk_error_" + code) : "join_failed");
      }}

      function recordAttendeeList(rawList) {{
        if (!Array.isArray(rawList)) return;
        state.attendees = rawList.map((u) => ({{
          userId: Number(u && u.userId) || 0,
          userName: String((u && (u.userName || u.displayName)) || ""),
          isHost: Boolean(u && u.isHost),
          isCoHost: Boolean(u && u.isCoHost),
          bVideoOn: Boolean(u && u.bVideoOn),
          muted: Boolean(u && u.muted),
        }}));
        state.attendeesCount = state.attendees.length;
        if (state.attendees.length > 0 && !state.botUserId) {{
          // ZoomMtg getAttendeeslist puts currentUser at index 0.
          state.botUserId = Number(state.attendees[0].userId) || 0;
        }}
      }}

      function refreshAttendees(force) {{
        return new Promise((resolve) => {{
          if (typeof ZoomMtg === "undefined" || !ZoomMtg.getAttendeeslist) {{
            resolve(state.attendees);
            return;
          }}
          const now = Date.now();
          if (!force && now - state.lastAttendeePollAt < 900) {{
            resolve(state.attendees);
            return;
          }}
          state.lastAttendeePollAt = now;
          try {{
            let done = false;
            const finish = (items) => {{
              if (done) return;
              done = true;
              clearTimeout(tid);
              resolve(items);
            }};
            const tid = setTimeout(() => finish(state.attendees), 1500);
            const invoked = ZoomMtg.getAttendeeslist({{
              success: function (res) {{
                const result = res && res.result;
                if (result && Array.isArray(result.attendeesList)) {{
                  recordAttendeeList(result.attendeesList);
                }} else if (typeof result === "string" && result.toLowerCase().includes("waiting room")) {{
                  state.waitingRoom = true;
                }}
                finish(state.attendees);
              }},
              error: function () {{
                finish(state.attendees);
              }},
            }});
            if (invoked === false) finish(state.attendees);
          }} catch (_) {{
            resolve(state.attendees);
          }}
        }});
      }}

      function fetchCurrentUser() {{
        return new Promise((resolve) => {{
          if (typeof ZoomMtg === "undefined" || !ZoomMtg.getCurrentUser) {{
            resolve(null);
            return;
          }}
          try {{
            let done = false;
            const finish = (val) => {{
              if (done) return;
              done = true;
              clearTimeout(tid);
              resolve(val);
            }};
            const tid = setTimeout(() => finish(null), 1500);
            const invoked = ZoomMtg.getCurrentUser({{
              success: function (res) {{
                const cu = res && res.result && res.result.currentUser;
                if (cu && cu.userId) {{
                  state.botUserId = Number(cu.userId) || state.botUserId;
                }}
                finish(cu || null);
              }},
              error: function () {{
                finish(null);
              }},
            }});
            if (invoked === false) finish(null);
          }} catch (_) {{
            resolve(null);
          }}
        }});
      }}

      function tryAutoEnableAudioAndVideo() {{
        try {{
          const audioBtns = document.querySelectorAll(
            '.join-audio-by-voip__join-btn, button[aria-label*="Join Audio"], button[aria-label*="Join audio"]'
          );
          for (const btn of audioBtns) {{
            if (btn && btn.offsetParent !== null) {{
              btn.click();
              state.audioJoined = true;
              break;
            }}
          }}
        }} catch (_) {{}}
        if (!state.botUserId) {{
          void fetchCurrentUser();
        }}
        try {{
          const startVideoBtn = document.querySelector(
            'button[aria-label*="Start Video"], button[aria-label*="Start my video"]'
          );
          if (startVideoBtn && startVideoBtn.offsetParent !== null) {{
            startVideoBtn.click();
          }}
        }} catch (_) {{}}
      }}

      function rememberSentText(msg) {{
        const norm = String(msg || "").trim();
        if (!norm) return;
        const now = Date.now();
        state.recentSentTexts.push({{ text: norm, ts: now }});
        state.recentSentTexts = state.recentSentTexts.filter((x) => now - x.ts < 12000);
      }}

      function wasRecentlySentByBot(msg) {{
        const norm = String(msg || "").trim();
        if (!norm) return true;
        const now = Date.now();
        state.recentSentTexts = state.recentSentTexts.filter((x) => now - x.ts < 12000);
        return state.recentSentTexts.some((x) => x.text === norm);
      }}

      window.__AI_ZOOM_SDK_BRIDGE__ = {{
        isSdkPage: true,
        getState: function () {{
          const domText = (document.body && document.body.innerText) ? document.body.innerText.toLowerCase() : "";
          const waitingDom =
            domText.includes("waiting room") ||
            domText.includes("let you in soon") ||
            domText.includes("waiting for the host");
          const endedDom =
            domText.includes("meeting has been ended") ||
            domText.includes("this meeting ended");
          const removedDom =
            domText.includes("removed from the meeting") ||
            domText.includes("removed by the host");
          return {{
            sdkReady: state.sdkReady,
            joined: state.joined,
            wasJoined: state.wasJoined,
            disconnected: state.disconnected || endedDom || removedDom,
            waitingRoom: Boolean(state.waitingRoom || (!state.joined && waitingDom)),
            hostEnded: Boolean(state.hostEnded || endedDom),
            removed: Boolean(state.removed || removedDom),
            meetingStatus: state.meetingStatus,
            attendeesCount: state.attendeesCount,
            attendees: state.attendees.slice(),
            botUserId: state.botUserId,
            blockedReason: state.blockedReason,
            lastError: state.lastError,
            audioJoined: state.audioJoined,
          }};
        }},
        refreshAttendees: refreshAttendees,
        sendChat: function (message) {{
          const txt = String(message || "").trim();
          if (!txt || typeof ZoomMtg === "undefined" || !ZoomMtg.sendChat) {{
            return Promise.resolve({{ ok: false, error: "sdk_chat_unavailable" }});
          }}
          rememberSentText(txt);
          return new Promise((resolve) => {{
            let done = false;
            const finish = (val) => {{
              if (done) return;
              done = true;
              clearTimeout(tid);
              resolve(val);
            }};
            const tid = setTimeout(() => finish({{ ok: false, error: "send_chat_timeout" }}), 2000);
            try {{
              const invoked = ZoomMtg.sendChat({{
                message: txt,
                userId: 0,
                success: function () {{
                  finish({{ ok: true }});
                }},
                error: function (err) {{
                  finish({{
                    ok: false,
                    error: (err && (err.errorMessage || err.reason)) || "send_chat_failed",
                  }});
                }},
              }});
              if (invoked === false) finish({{ ok: false, error: "send_chat_rejected" }});
            }} catch (e) {{
              finish({{ ok: false, error: String(e) }});
            }}
          }});
        }},
        drainIncomingChats: function () {{
          const items = state.incomingChats.slice();
          state.incomingChats = [];
          return items;
        }},
        admitAll: function () {{
          return new Promise((resolve) => {{
            if (typeof ZoomMtg === "undefined" || !ZoomMtg.admitAll) {{
              resolve({{ ok: false }});
              return;
            }}
            let done = false;
            const finish = (val) => {{
              if (done) return;
              done = true;
              clearTimeout(tid);
              resolve(val);
            }};
            const tid = setTimeout(() => finish({{ ok: false }}), 1500);
            try {{
              const invoked = ZoomMtg.admitAll({{
                success: function () {{ finish({{ ok: true }}); }},
                error: function () {{ finish({{ ok: false }}); }},
              }});
              if (invoked === false) finish({{ ok: false }});
            }} catch (_) {{
              finish({{ ok: false }});
            }}
          }});
        }},
        startScreenShare: function () {{
          return new Promise((resolve) => {{
            if (typeof ZoomMtg === "undefined" || !ZoomMtg.startScreenShare) {{
              resolve({{ ok: false, error: "share_unavailable" }});
              return;
            }}
            let done = false;
            const finish = (val) => {{
              if (done) return;
              done = true;
              clearTimeout(tid);
              resolve(val);
            }};
            const tid = setTimeout(() => finish({{ ok: false, error: "share_timeout" }}), 2500);
            try {{
              const invoked = ZoomMtg.startScreenShare({{
                hideShareAudioOption: true,
                success: function () {{ finish({{ ok: true }}); }},
                error: function (err) {{
                  finish({{ ok: false, error: (err && (err.errorMessage || err.reason)) || "share_failed" }});
                }},
              }});
              if (invoked === false) finish({{ ok: false, error: "share_rejected" }});
            }} catch (e) {{
              finish({{ ok: false, error: String(e) }});
            }}
          }});
        }},
        ensureMediaJoined: function () {{
          tryAutoEnableAudioAndVideo();
          return true;
        }},
        setMuted: async function (muted) {{
          const wantMute = !!muted;
          if (typeof ZoomMtg === "undefined" || typeof ZoomMtg.mute !== "function") {{
            return {{ ok: false, error: "sdk_mute_unavailable" }};
          }}
          if (!state.botUserId) {{
            await fetchCurrentUser();
          }}
          if (!state.botUserId) {{
            await refreshAttendees(true);
          }}
          const uid = Number(state.botUserId) || 0;
          if (!uid) {{
            return {{ ok: false, error: "bot_user_id_unavailable" }};
          }}
          return await new Promise((resolve) => {{
            let done = false;
            const finish = (val) => {{
              if (done) return;
              done = true;
              clearTimeout(tid);
              resolve(val);
            }};
            const tid = setTimeout(() => finish({{ ok: false, error: "sdk_mute_timeout" }}), 1500);
            try {{
              // ZoomMtg.mute v6+ requires numeric userId and synchronously returns false (without invoking callbacks) on rate-limit or invalid args.
              const invoked = ZoomMtg.mute({{
                userId: uid,
                mute: wantMute,
                success: function () {{
                  finish({{ ok: true, muted: wantMute }});
                }},
                error: function (err) {{
                  finish({{
                    ok: false,
                    error: (err && (err.errorMessage || err.reason)) || "sdk_mute_failed",
                  }});
                }},
              }});
              if (invoked === false) {{
                finish({{ ok: false, error: "sdk_mute_rejected" }});
              }}
            }} catch (e) {{
              finish({{ ok: false, error: String(e) }});
            }}
          }});
        }},
        leave: function () {{
          return new Promise((resolve) => {{
            if (typeof ZoomMtg === "undefined" || !ZoomMtg.leaveMeeting) {{
              resolve({{ ok: true }});
              return;
            }}
            let done = false;
            const finish = (val) => {{
              if (done) return;
              done = true;
              clearTimeout(tid);
              resolve(val);
            }};
            const tid = setTimeout(() => finish({{ ok: false }}), 1500);
            try {{
              const invoked = ZoomMtg.leaveMeeting({{
                success: function () {{ finish({{ ok: true }}); }},
                error: function () {{ finish({{ ok: false }}); }},
              }});
              if (invoked === false) finish({{ ok: false }});
            }} catch (_) {{
              finish({{ ok: false }});
            }}
          }});
        }},
      }};

      if (typeof ZoomMtg === "undefined") {{
        state.blockedReason = "zoom_sdk_bundle_missing";
        state.lastError = {{ errorCode: -1, errorMessage: "ZoomMtg global did not load from " + cfg.jsLibUrl }};
        setBadge("Error: ZoomMtg script failed to load");
        return;
      }}

      const resolvedJsLibUrl = (cfg.useLocalLib && String(cfg.jsLibUrl || "").startsWith("/"))
        ? (window.location.origin + cfg.jsLibUrl)
        : cfg.jsLibUrl;

      try {{
        ZoomMtg.setZoomJSLib(resolvedJsLibUrl, "/av");
        ZoomMtg.preLoadWasm();
        ZoomMtg.prepareWebSDK();
      }} catch (e) {{
        state.blockedReason = "zoom_sdk_prepare_failed";
        state.lastError = {{ errorCode: -2, errorMessage: String(e) }};
        setBadge("Error preparing Zoom SDK");
        return;
      }}

      try {{
        ZoomMtg.inMeetingServiceListener("onMeetingStatus", function (data) {{
          const st = Number(data && data.status);
          state.meetingStatus = Number.isFinite(st) ? st : state.meetingStatus;
          if (st === 2) {{
            state.joined = true;
            state.wasJoined = true;
            state.waitingRoom = false;
            setBadge("Zoom SDK Connected");
            fetchCurrentUser();
            refreshAttendees(true);
            setTimeout(tryAutoEnableAudioAndVideo, 700);
          }} else if (st === 3) {{
            if (state.wasJoined) state.disconnected = true;
            state.joined = false;
            setBadge("Disconnected");
          }} else if (st === 4) {{
            setBadge("Reconnecting...");
          }}
        }});

        ZoomMtg.inMeetingServiceListener("onUserIsInWaitingRoom", function (data) {{
          if (!data || data.self === undefined || data.self) {{
            const inWr = Boolean(data && (data.isInWaitingRoom !== undefined ? data.isInWaitingRoom : data));
            state.waitingRoom = inWr;
            if (inWr) setBadge("Waiting Room");
          }}
        }});

        ZoomMtg.inMeetingServiceListener("onUserJoin", function () {{
          refreshAttendees(false);
        }});

        ZoomMtg.inMeetingServiceListener("onUserLeave", function () {{
          refreshAttendees(true);
        }});

        ZoomMtg.inMeetingServiceListener("onUserUpdate", function () {{
          refreshAttendees(false);
        }});

        ZoomMtg.inMeetingServiceListener("onReceiveChatMsg", function (data) {{
          if (!data) return;
          const content = data.content;
          const text = String(
            (content && typeof content === "object" ? (content.text || content.message) : content) ||
            data.message ||
            (data.chatMsg && (data.chatMsg.text || data.chatMsg.message)) ||
            ""
          ).trim();
          if (!text) return;
          const msgId = String((content && content.messageId) || data.msgId || "");
          if (msgId) {{
            if (state.seenMsgIds.has(msgId)) return;
            state.seenMsgIds.add(msgId);
          }}
          const senderId = Number(data.senderId) || 0;
          const senderName = String(data.sender || data.senderName || "").trim();
          if (state.botUserId && senderId && senderId === state.botUserId) return;
          if (
            senderName &&
            senderName.toLowerCase() === String(cfg.userName || "").trim().toLowerCase() &&
            wasRecentlySentByBot(text)
          ) {{
            return;
          }}
          if (wasRecentlySentByBot(text)) return;
          state.chatSeq += 1;
          state.incomingChats.push({{
            id: msgId || ("zmsdk_" + state.chatSeq),
            sender: senderName || "Candidate",
            senderId: senderId,
            text: text,
            ts: Date.now(),
          }});
          if (state.incomingChats.length > 80) {{
            state.incomingChats.splice(0, state.incomingChats.length - 80);
          }}
        }});
      }} catch (e) {{
        console.warn("[ZoomSDKBot] listener registration warning:", e);
      }}

      ZoomMtg.init({{
        leaveUrl: "about:blank",
        patchJsMedia: !cfg.useLocalLib,
        isSupportAV: true,
        isSupportChat: true,
        isSupportQA: false,
        isSupportCC: false,
        isSupportPolling: false,
        isSupportBreakout: false,
        screenShare: true,
        disableInvite: true,
        disableCallOut: true,
        disableRecord: true,
        disableJoinAudio: false,
        showMeetingHeader: false,
        success: function () {{
          state.sdkReady = true;
          setBadge("Joining meeting " + cfg.meetingNumber + "...");
          const joinArgs = {{
            signature: cfg.signature,
            meetingNumber: cfg.meetingNumber,
            userName: cfg.userName,
            userEmail: cfg.userEmail || "",
            passWord: cfg.passWord || "",
            success: function () {{
              state.joined = true;
              state.wasJoined = true;
              state.waitingRoom = false;
              setBadge("Zoom SDK Connected");
              fetchCurrentUser();
              refreshAttendees(true);
              setTimeout(tryAutoEnableAudioAndVideo, 700);
              setTimeout(tryAutoEnableAudioAndVideo, 2000);
            }},
            error: function (err) {{
              state.lastError = err || {{ errorMessage: "ZoomMtg.join failed" }};
              state.blockedReason = classifyError(err);
              setBadge("Join Error: " + state.blockedReason);
            }},
          }};
          if (cfg.zak) {{
            joinArgs.zak = cfg.zak;
          }}
          ZoomMtg.join(joinArgs);
        }},
        error: function (err) {{
          state.lastError = err || {{ errorMessage: "ZoomMtg.init failed" }};
          state.blockedReason = classifyError(err);
          setBadge("Init Error: " + state.blockedReason);
        }},
      }});
    }})();
  </script>
</body>
</html>
"""
