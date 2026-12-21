/**
 * Self-Hosted AI Interviewer Bot — On-Demand Admin Live Intercom & Audio Bridge.
 *
 * Runs inside the active meeting frame (main page or Zoom webclient iframe).
 * Connects a single P2P RTCPeerConnection ONLY when an Admin opens Live View:
 *  - Outbound audio: sends captured candidate meeting mix (`__AI_INTERVIEWER_AUDIO__`)
 *    when Admin opens Live View (unmuted in browser only when Admin clicks Listen Audio).
 *  - Inbound audio: pipes Admin's Talk microphone directly into the bot's virtual mic
 *    (`__AI_INTERVIEWER_DISPLAY__.attachTalkAudioStream`) so candidates in Zoom/Meet/Teams hear Admin.
 */
(() => {
  if (window.__AI_BOT_INTERCOM__) return;

  const RTC_CONFIG = {
    iceServers: [
      { urls: "stun:stun.l.google.com:19302" },
      { urls: "stun:stun1.l.google.com:19302" },
    ],
    iceCandidatePoolSize: 4,
  };

  let pc = null;
  let pendingIce = [];

  function emitSignal(payload) {
    try {
      const fn =
        typeof window.__onBotWebRtcSignal === "function"
          ? window.__onBotWebRtcSignal
          : typeof window.parent !== "undefined" && typeof window.parent.__onBotWebRtcSignal === "function"
          ? window.parent.__onBotWebRtcSignal
          : typeof window.top !== "undefined" && typeof window.top.__onBotWebRtcSignal === "function"
          ? window.top.__onBotWebRtcSignal
          : null;
      if (fn) fn(payload);
    } catch (_) {}
  }

  function closePeer(resetTalk = false) {
    pendingIce = [];
    if (pc) {
      try {
        pc.onicecandidate = null;
        pc.ontrack = null;
        pc.onconnectionstatechange = null;
        pc.close();
      } catch (_) {}
      pc = null;
    }
    if (resetTalk) {
      try {
        window.__AI_INTERVIEWER_DISPLAY__?.setTalkActive?.(false);
      } catch (_) {}
    }
  }

  async function flushIce() {
    if (!pc || !pc.remoteDescription?.type) return;
    while (pendingIce.length > 0) {
      const c = pendingIce.shift();
      if (c) {
        try {
          await pc.addIceCandidate(new RTCIceCandidate(c));
        } catch (_) {}
      }
    }
  }

  async function createAndSendOffer() {
    closePeer();
    try {
      pc = new RTCPeerConnection(RTC_CONFIG);
      pc.__isAiBotIntercomPc = true;

      pc.onicecandidate = (ev) => {
        if (ev.candidate) {
          emitSignal({
            type: "ice-candidate",
            candidate: typeof ev.candidate.toJSON === "function" ? ev.candidate.toJSON() : ev.candidate,
          });
        }
      };

      pc.ontrack = (ev) => {
        if (ev.track) ev.track.__isAiInterviewerBot = true;
        const inc = (ev.streams && ev.streams[0]) || new MediaStream([ev.track]);
        inc.__isAiInterviewerBot = true;
        if (ev.track && ev.track.kind === "audio") {
          try {
            window.__AI_INTERVIEWER_DISPLAY__?.attachTalkAudioStream?.(inc);
          } catch (_) {}
        }
      };

      const mixedTrack = window.__AI_INTERVIEWER_AUDIO__?.getMixedAudioTrack?.() || null;
      if (mixedTrack) {
        pc.addTrack(mixedTrack, new MediaStream([mixedTrack]));
      } else if (typeof pc.addTransceiver === "function") {
        pc.addTransceiver("audio", { direction: "sendrecv" });
      }

      let cameraStreamId = null;
      const camStream = window.__AI_CANDIDATE_VIDEO__?.getLiveVideoStream?.() || null;
      const camTrack = camStream && typeof camStream.getVideoTracks === "function" ? camStream.getVideoTracks()[0] : null;
      if (camTrack && camTrack.readyState === "live") {
        pc.addTrack(camTrack, camStream);
        cameraStreamId = camStream.id;
      }

      const offer = await pc.createOffer({ offerToReceiveAudio: true, offerToReceiveVideo: false });
      await pc.setLocalDescription(offer);
      emitSignal({
        type: "offer",
        sdp: { type: offer.type, sdp: offer.sdp },
        cameraStreamId,
      });
      return true;
    } catch (e) {
      closePeer();
      return false;
    }
  }

  window.__AI_BOT_INTERCOM__ = {
    async handleSignal(msg) {
      if (!msg || !msg.type) return { ok: false };
      switch (msg.type) {
        case "admin-joined":
        case "request-offer":
          return { ok: await createAndSendOffer() };
        case "answer":
          if (pc && msg.sdp) {
            try {
              await pc.setRemoteDescription(new RTCSessionDescription(msg.sdp));
              await flushIce();
              return { ok: true };
            } catch (_) {
              return { ok: false };
            }
          }
          return { ok: false };
        case "ice-candidate":
          if (msg.candidate && pc) {
            if (pc.remoteDescription?.type) {
              try {
                await pc.addIceCandidate(new RTCIceCandidate(msg.candidate));
              } catch (_) {}
            } else {
              pendingIce.push(msg.candidate);
            }
            return { ok: true };
          }
          return { ok: false };
        case "talk-state":
          try {
            window.__AI_INTERVIEWER_DISPLAY__?.setTalkActive?.(!!msg.talking);
          } catch (_) {}
          return { ok: true };
        case "admin-left":
          closePeer(true);
          return { ok: true };
        default:
          return { ok: false };
      }
    },
    close() {
      closePeer(true);
      return { ok: true };
    },
    getStatus() {
      return {
        hasPeer: Boolean(pc),
        connectionState: pc ? pc.connectionState : "disconnected",
        signalingState: pc ? pc.signalingState : "closed",
      };
    },
  };
})();
