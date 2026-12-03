import { Injectable } from '@angular/core';

@Injectable({ providedIn: 'root' })
export class FaceIdService {
  private loadPromise: Promise<any> | null = null;
  private lumCanvas: HTMLCanvasElement | null = null;
  private frameCanvas: HTMLCanvasElement | null = null;
  private fallbackAttempted = false;

  async ensureLoaded(): Promise<any> {
    if (this.loadPromise) return this.loadPromise;
    this.loadPromise = (async () => {
      if (!(window as any).faceapi) {
        await new Promise<void>((resolve, reject) => {
          const script = document.createElement('script');
          script.src = '/assets/face-lib/face-api.min.js';
          script.async = true;
          script.onload = () => resolve();
          script.onerror = () => reject(new Error('Could not load face-api bundle.'));
          document.head.appendChild(script);
        });
      }
      const fa = (window as any).faceapi;
      try {
        // Avoid float16 texture underflow/collapse in ResNet-34 faceRecognitionNet on Windows WebGL drivers.
        fa.tf?.ENV?.set?.('WEBGL_FORCE_F16_TEXTURES', false);
      } catch {}
      const modelUri = '/assets/face-models';
      if (!fa.nets.tinyFaceDetector.isLoaded) {
        await fa.nets.tinyFaceDetector.loadFromUri(modelUri);
      }
      if (!fa.nets.faceLandmark68Net.isLoaded) {
        await fa.nets.faceLandmark68Net.loadFromUri(modelUri);
      }
      if (!fa.nets.faceRecognitionNet.isLoaded) {
        await fa.nets.faceRecognitionNet.loadFromUri(modelUri);
      }
      return fa;
    })().catch((err) => {
      this.loadPromise = null;
      throw err;
    });
    return this.loadPromise;
  }

  private captureVideoFrameCanvas(video: HTMLVideoElement): HTMLCanvasElement | null {
    if (!video || !video.videoWidth || !video.videoHeight || video.readyState < 2) {
      return null;
    }
    if (!this.frameCanvas) {
      this.frameCanvas = document.createElement('canvas');
    }
    if (this.frameCanvas.width !== video.videoWidth || this.frameCanvas.height !== video.videoHeight) {
      this.frameCanvas.width = video.videoWidth;
      this.frameCanvas.height = video.videoHeight;
    }
    const ctx = this.frameCanvas.getContext('2d', { willReadFrequently: true });
    if (!ctx) return null;
    ctx.drawImage(video, 0, 0, this.frameCanvas.width, this.frameCanvas.height);
    return this.frameCanvas;
  }

  isValidDescriptor(desc: number[] | null | undefined): desc is number[] {
    if (!desc || desc.length !== 128) return false;
    let min = Infinity;
    let max = -Infinity;
    let sumSq = 0;
    for (let i = 0; i < 128; i++) {
      const v = desc[i];
      if (!Number.isFinite(v)) return false;
      if (v < min) min = v;
      if (v > max) max = v;
      sumSq += v * v;
    }
    return sumSq > 1e-6 && max - min >= 0.05;
  }

  private async switchToCpuBackendAndReload(fa: any): Promise<boolean> {
    if (this.fallbackAttempted) return false;
    this.fallbackAttempted = true;
    try {
      console.warn('[FaceIdService] Collapsed descriptor detected; switching TF backend to CPU and reloading face models.');
      if (fa.tf?.getBackend?.() !== 'cpu' && fa.tf?.setBackend) {
        await fa.tf.setBackend('cpu');
        await fa.tf.ready?.();
      }
      try {
        const freshUri = '/face-models/v2';
        await fa.nets.tinyFaceDetector.loadFromUri(freshUri);
        await fa.nets.faceLandmark68Net.loadFromUri(freshUri);
        await fa.nets.faceRecognitionNet.loadFromUri(freshUri);
      } catch {
        const modelUri = '/assets/face-models';
        await fa.nets.tinyFaceDetector.loadFromUri(modelUri);
        await fa.nets.faceLandmark68Net.loadFromUri(modelUri);
        await fa.nets.faceRecognitionNet.loadFromUri(modelUri);
      }
      return true;
    } catch (err) {
      console.warn('[FaceIdService] CPU backend fallback failed:', err);
      return false;
    }
  }

  getAverageBrightness(video: HTMLVideoElement): number {
    if (!video || !video.videoWidth) return 128;
    if (!this.lumCanvas) {
      this.lumCanvas = document.createElement('canvas');
      this.lumCanvas.width = 64;
      this.lumCanvas.height = 48;
    }
    const ctx = this.lumCanvas.getContext('2d', { willReadFrequently: true });
    if (!ctx) return 128;
    ctx.drawImage(video, 0, 0, 64, 48);
    const data = ctx.getImageData(0, 0, 64, 48).data;
    let sum = 0;
    for (let i = 0; i < data.length; i += 4) {
      sum += 0.299 * data[i] + 0.587 * data[i + 1] + 0.114 * data[i + 2];
    }
    return sum / (64 * 48);
  }

  normalizeDescriptor(raw: ArrayLike<number>): number[] {
    let norm = 0;
    for (let i = 0; i < raw.length; i++) norm += raw[i] * raw[i];
    norm = Math.sqrt(norm);
    const out: number[] = new Array(128);
    for (let i = 0; i < 128; i++) {
      out[i] = norm > 0 ? raw[i] / norm : raw[i];
    }
    return out;
  }

  averageDescriptors(list: number[][]): number[] {
    const valid = list.filter((d) => this.isValidDescriptor(d));
    if (!valid.length) return [];
    const avg = new Array(128).fill(0);
    for (let i = 0; i < 128; i++) {
      avg[i] = valid.reduce((s, d) => s + (d[i] || 0), 0) / valid.length;
    }
    return this.normalizeDescriptor(avg);
  }

  async detectWithLandmarks(video: HTMLVideoElement): Promise<any[]> {
    const fa = await this.ensureLoaded();
    const input = this.captureVideoFrameCanvas(video) || video;
    return fa
      .detectAllFaces(input, new fa.TinyFaceDetectorOptions({ inputSize: 160, scoreThreshold: 0.35 }))
      .withFaceLandmarks();
  }

  async inspectFrame(
    video: HTMLVideoElement,
    withDescriptor = true
  ): Promise<{ faceCount: number; descriptor: number[] | null; landmarks: any | null }> {
    const fa = await this.ensureLoaded();
    const frameCanvas = this.captureVideoFrameCanvas(video);
    if (!frameCanvas) {
      return { faceCount: 0, descriptor: null, landmarks: null };
    }
    const opts = new fa.TinyFaceDetectorOptions({ inputSize: 320, scoreThreshold: 0.38 });
    if (withDescriptor) {
      let dets = await fa.detectAllFaces(frameCanvas, opts).withFaceLandmarks().withFaceDescriptors();
      if (!dets || dets.length === 0) return { faceCount: 0, descriptor: null, landmarks: null };
      if (dets.length > 1) return { faceCount: dets.length, descriptor: null, landmarks: dets[0].landmarks };

      let desc = dets[0]?.descriptor ? this.normalizeDescriptor(dets[0].descriptor) : null;
      if (!this.isValidDescriptor(desc)) {
        const switched = await this.switchToCpuBackendAndReload(fa);
        if (switched) {
          dets = await fa.detectAllFaces(frameCanvas, opts).withFaceLandmarks().withFaceDescriptors();
          if (dets && dets.length === 1 && dets[0]?.descriptor) {
            desc = this.normalizeDescriptor(dets[0].descriptor);
          }
        }
      }
      if (!this.isValidDescriptor(desc)) {
        return { faceCount: 1, descriptor: null, landmarks: dets[0].landmarks };
      }
      return { faceCount: 1, descriptor: desc, landmarks: dets[0].landmarks };
    }
    const dets = await fa.detectAllFaces(frameCanvas, opts);
    return { faceCount: dets?.length || 0, descriptor: null, landmarks: null };
  }

  captureSnapshot(video: HTMLVideoElement, width = 320, quality = 0.78): string {
    if (!video || !video.videoWidth) return '';
    const c = document.createElement('canvas');
    c.width = width;
    c.height = Math.round((video.videoHeight / video.videoWidth) * width) || 240;
    c.getContext('2d')?.drawImage(video, 0, 0, c.width, c.height);
    return c.toDataURL('image/jpeg', quality);
  }

  calcEyeAspectRatio(eye: Array<{ x: number; y: number }>): number {
    const d = (a: { x: number; y: number }, b: { x: number; y: number }) => Math.hypot(a.x - b.x, a.y - b.y);
    return (d(eye[1], eye[5]) + d(eye[2], eye[4])) / (2.0 * d(eye[0], eye[3]) + 1e-6);
  }
}
