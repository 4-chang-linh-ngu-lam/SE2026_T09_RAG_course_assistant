'use client';

import { useEffect, useId, useRef, useState } from 'react';

export type WolfAuthState = 'idle' | 'typing' | 'cover-eyes' | 'peek';

interface InteractiveAuthWolfProps {
  state: WolfAuthState;
  /** 0..1 horizontal gaze bias while typing username */
  typingProgress?: number;
  size?: number;
  className?: string;
}

const STATE_LABELS: Record<WolfAuthState, string> = {
  idle: 'Sói Lumi đang nhìn theo con trỏ chuột',
  typing: 'Sói Lumi đang dõi theo tên đăng nhập',
  'cover-eyes': 'Sói Lumi đang che mắt khi bạn nhập mật khẩu',
  peek: 'Sói Lumi đang ti hí mắt nhìn trộm khi mật khẩu hiển thị',
};

interface PoseFrame {
  gazeX: number;
  gazeY: number;
  leftPawX: number;
  leftPawY: number;
  leftPawRot: number;
  rightPawX: number;
  rightPawY: number;
  rightPawRot: number;
  earSpread: number;
}

const REST_LEFT_PAW = { x: 48, y: 214, rot: -16 };
const REST_RIGHT_PAW = { x: 172, y: 214, rot: 16 };
const COVER_LEFT_PAW = { x: 87, y: 102, rot: 14 };
const COVER_RIGHT_PAW = { x: 133, y: 102, rot: -14 };
const PEEK_RIGHT_PAW = { x: 148, y: 144, rot: 22 };

/**
 * Interactive Lumi wolf mascot for authentication screens:
 * - Smoothly tracks the mouse cursor with pupils, glasses, muzzle, and gentle head tilt.
 * - Organic curved sweater arms remain seamlessly anchored to the wolf's shoulders at every pose.
 * - Covers both eyes with fluffy paws while entering a hidden password.
 * - Lowers the right paw and squints ("ti hí") when Show Password is toggled on.
 */
export function InteractiveAuthWolf({
  state,
  typingProgress = 0.5,
  size = 156,
  className = '',
}: InteractiveAuthWolfProps) {
  const uid = useId().replace(/:/g, '');
  const bgId = `auth-wolf-bg-${uid}`;
  const sweaterId = `auth-wolf-sweater-${uid}`;
  const clipId = `auth-wolf-clip-${uid}`;
  const svgRef = useRef<SVGSVGElement>(null);

  // Target values updated by pointer & form state
  const targetRef = useRef<PoseFrame>({
    gazeX: 0,
    gazeY: 0,
    leftPawX: REST_LEFT_PAW.x,
    leftPawY: REST_LEFT_PAW.y,
    leftPawRot: REST_LEFT_PAW.rot,
    rightPawX: REST_RIGHT_PAW.x,
    rightPawY: REST_RIGHT_PAW.y,
    rightPawRot: REST_RIGHT_PAW.rot,
    earSpread: 0,
  });

  // Current interpolated frame for silky-smooth organic motion
  const currentRef = useRef<PoseFrame>({ ...targetRef.current });
  const rafRef = useRef<number>(0);
  const startLoopRef = useRef<() => void>(() => {});
  const [frame, setFrame] = useState<PoseFrame>(() => ({ ...targetRef.current }));

  // Update pose targets whenever auth state or typing progress changes
  useEffect(() => {
    const t = targetRef.current;
    if (state === 'cover-eyes') {
      t.gazeX = 0;
      t.gazeY = 0.15;
      t.leftPawX = COVER_LEFT_PAW.x;
      t.leftPawY = COVER_LEFT_PAW.y;
      t.leftPawRot = COVER_LEFT_PAW.rot;
      t.rightPawX = COVER_RIGHT_PAW.x;
      t.rightPawY = COVER_RIGHT_PAW.y;
      t.rightPawRot = COVER_RIGHT_PAW.rot;
      t.earSpread = 10;
    } else if (state === 'peek') {
      t.gazeX = 0.28;
      t.gazeY = 0.82;
      t.leftPawX = COVER_LEFT_PAW.x;
      t.leftPawY = COVER_LEFT_PAW.y;
      t.leftPawRot = COVER_LEFT_PAW.rot;
      t.rightPawX = PEEK_RIGHT_PAW.x;
      t.rightPawY = PEEK_RIGHT_PAW.y;
      t.rightPawRot = PEEK_RIGHT_PAW.rot;
      t.earSpread = 6;
    } else if (state === 'typing') {
      const clamped = Math.max(0, Math.min(1, typingProgress));
      t.gazeX = (clamped - 0.5) * 1.45;
      t.gazeY = 0.78;
      t.leftPawX = REST_LEFT_PAW.x;
      t.leftPawY = REST_LEFT_PAW.y;
      t.leftPawRot = REST_LEFT_PAW.rot;
      t.rightPawX = REST_RIGHT_PAW.x;
      t.rightPawY = REST_RIGHT_PAW.y;
      t.rightPawRot = REST_RIGHT_PAW.rot;
      t.earSpread = 0;
    } else {
      t.leftPawX = REST_LEFT_PAW.x;
      t.leftPawY = REST_LEFT_PAW.y;
      t.leftPawRot = REST_LEFT_PAW.rot;
      t.rightPawX = REST_RIGHT_PAW.x;
      t.rightPawY = REST_RIGHT_PAW.y;
      t.rightPawRot = REST_RIGHT_PAW.rot;
      t.earSpread = 0;
    }
    startLoopRef.current();
  }, [state, typingProgress]);

  // On-demand pointer/mouse tracking + auto-pausing rAF lerp loop (zero idle CPU)
  useEffect(() => {
    if (typeof window === 'undefined') return;
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    const step = () => {
      rafRef.current = 0;
      const c = currentRef.current;
      const t = targetRef.current;

      if (reducedMotion) {
        Object.assign(c, t);
        setFrame({ ...c });
        return;
      }

      const gazeEase = 0.24;
      const pawEase = 0.2;

      c.gazeX += (t.gazeX - c.gazeX) * gazeEase;
      c.gazeY += (t.gazeY - c.gazeY) * gazeEase;
      c.leftPawX += (t.leftPawX - c.leftPawX) * pawEase;
      c.leftPawY += (t.leftPawY - c.leftPawY) * pawEase;
      c.leftPawRot += (t.leftPawRot - c.leftPawRot) * pawEase;
      c.rightPawX += (t.rightPawX - c.rightPawX) * pawEase;
      c.rightPawY += (t.rightPawY - c.rightPawY) * pawEase;
      c.rightPawRot += (t.rightPawRot - c.rightPawRot) * pawEase;
      c.earSpread += (t.earSpread - c.earSpread) * pawEase;

      const delta =
        Math.abs(t.gazeX - c.gazeX) +
        Math.abs(t.gazeY - c.gazeY) +
        Math.abs(t.leftPawX - c.leftPawX) +
        Math.abs(t.leftPawY - c.leftPawY) +
        Math.abs(t.rightPawX - c.rightPawX) +
        Math.abs(t.rightPawY - c.rightPawY) +
        Math.abs(t.earSpread - c.earSpread);

      if (delta > 0.02) {
        setFrame({ ...c });
        rafRef.current = window.requestAnimationFrame(step);
      } else {
        Object.assign(c, t);
        setFrame({ ...c });
      }
    };

    const startLoop = () => {
      if (!rafRef.current) {
        rafRef.current = window.requestAnimationFrame(step);
      }
    };
    startLoopRef.current = startLoop;

    const updateGazeFromClient = (clientX: number, clientY: number) => {
      if (state === 'cover-eyes') return;
      const svg = svgRef.current;
      if (!svg) return;
      const rect = svg.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const cx = rect.left + rect.width / 2;
      const cy = rect.top + rect.height / 2;
      const dx = clientX - cx;
      const dy = clientY - cy;
      const dist = Math.hypot(dx, dy);
      const maxDist = Math.min(window.innerWidth, window.innerHeight) * 0.42 || 280;
      const strength = Math.min(1, dist / maxDist);
      const angle = Math.atan2(dy, dx);
      targetRef.current.gazeX = Math.cos(angle) * strength;
      targetRef.current.gazeY = Math.sin(angle) * strength;
      startLoop();
    };

    const onPointerMove = (e: PointerEvent) => updateGazeFromClient(e.clientX, e.clientY);
    const onMouseMove = (e: MouseEvent) => updateGazeFromClient(e.clientX, e.clientY);
    const onLeave = () => {
      if (state === 'idle') {
        targetRef.current.gazeX = 0;
        targetRef.current.gazeY = 0;
        startLoop();
      }
    };

    window.addEventListener('pointermove', onPointerMove, { passive: true });
    window.addEventListener('mousemove', onMouseMove, { passive: true });
    document.addEventListener('mouseleave', onLeave);
    startLoop();

    return () => {
      window.removeEventListener('pointermove', onPointerMove);
      window.removeEventListener('mousemove', onMouseMove);
      document.removeEventListener('mouseleave', onLeave);
      if (rafRef.current) {
        window.cancelAnimationFrame(rafRef.current);
        rafRef.current = 0;
      }
    };
  }, [state]);

  const isCovering = state === 'cover-eyes';
  const isPeeking = state === 'peek';

  // Expressive, clearly visible gaze tracking
  const pupilX = frame.gazeX * 6.8;
  const pupilY = frame.gazeY * 5.0;
  const headX = frame.gazeX * 4.8;
  const headY = frame.gazeY * 3.4 + (isCovering ? 2.5 : 0);
  const headRot = isPeeking ? 3.5 + frame.gazeX * 2.5 : frame.gazeX * 6.5;
  const muzzleX = frame.gazeX * 3.2;
  const muzzleY = frame.gazeY * 2.2;

  // Seamless curved arms anchored directly at the wolf's left & right shoulders
  // Left shoulder anchor: (56, 186), Right shoulder anchor: (164, 186)
  const leftElbowX = 34 + (frame.leftPawX - 48) * 0.25;
  const leftElbowY = 176 + (frame.leftPawY - 214) * 0.22;
  const rightElbowX = 186 + (frame.rightPawX - 172) * 0.25;
  const rightElbowY = 176 + (frame.rightPawY - 214) * 0.22;

  const leftArmPath = `M 56 186 Q ${leftElbowX.toFixed(1)} ${leftElbowY.toFixed(1)}, ${frame.leftPawX.toFixed(1)} ${(frame.leftPawY + 12).toFixed(1)}`;
  const rightArmPath = `M 164 186 Q ${rightElbowX.toFixed(1)} ${rightElbowY.toFixed(1)}, ${frame.rightPawX.toFixed(1)} ${(frame.rightPawY + 12).toFixed(1)}`;

  return (
    <svg
      ref={svgRef}
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 220 220"
      width={size}
      height={size}
      className={`auth-wolf-svg auth-wolf-${state} ${className}`.trim()}
      role="img"
      aria-label={STATE_LABELS[state]}
    >
      <defs>
        <linearGradient id={bgId} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stopColor="#eff6ff" />
          <stop offset="100%" stopColor="#dbeafe" />
        </linearGradient>
        <linearGradient id={sweaterId} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor="#2563eb" />
          <stop offset="100%" stopColor="#1d4ed8" />
        </linearGradient>
        <clipPath id={clipId}>
          <rect x="4" y="4" width="212" height="212" rx="48" />
        </clipPath>
      </defs>

      <g clipPath={`url(#${clipId})`}>
        {/* Background */}
        <rect x="4" y="4" width="212" height="212" rx="48" fill={`url(#${bgId})`} />
        <circle cx="110" cy="116" r="88" fill="#ffffff" opacity="0.58" />

        {/* Subtle Sparkles */}
        <path d="M32 46 L35 53 L42 56 L35 59 L32 66 L29 59 L22 56 L29 53 Z" fill="#93c5fd" opacity="0.85" />
        <circle cx="186" cy="50" r="3.5" fill="#60a5fa" opacity="0.7" />

        {/* Torso & Smooth Rounded Shoulders (School Sweater) */}
        <path
          d="M42 222 C44 176, 68 156, 110 156 C152 156, 176 176, 178 222 Z"
          fill={`url(#${sweaterId})`}
        />
        {/* Shirt V-Neck & Collar */}
        <path d="M88 158 L110 198 L132 158 Z" fill="#ffffff" />
        <path d="M88 158 L100 179 L110 168 Z" fill="#f1f5f9" stroke="#cbd5e1" strokeWidth="1.2" strokeLinejoin="round" />
        <path d="M132 158 L120 179 L110 168 Z" fill="#f1f5f9" stroke="#cbd5e1" strokeWidth="1.2" strokeLinejoin="round" />
        {/* School Tie */}
        <path d="M104 167 L116 167 L119 202 L110 212 L101 202 Z" fill="#0f172a" />
        <path d="M103 183 L117 178 L118 184 L102 189 Z" fill="#60a5fa" />
        {/* Neck Shadow */}
        <ellipse cx="110" cy="160" rx="20" ry="7" fill="#e2e8f0" />

        {/* Head Group (smooth SVG transform tracking cursor) */}
        <g transform={`translate(${headX.toFixed(2)}, ${headY.toFixed(2)}) rotate(${headRot.toFixed(2)}, 110, 120)`}>
          {/* Left Ear */}
          <g transform={`rotate(${(-frame.earSpread).toFixed(2)}, 84, 72)`}>
            <path d="M68 92 L55 38 C54 33, 60 30, 65 34 L96 64 Z" fill="#64748b" stroke="#334155" strokeWidth="2.8" strokeLinejoin="round" />
            <path d="M70 82 L63 47 L89 67 Z" fill="#fecdd3" />
          </g>

          {/* Right Ear */}
          <g transform={`rotate(${(isPeeking ? frame.earSpread * 0.4 : frame.earSpread).toFixed(2)}, 136, 72)`}>
            <path d="M152 92 L165 38 C166 33, 160 30, 155 34 L124 64 Z" fill="#64748b" stroke="#334155" strokeWidth="2.8" strokeLinejoin="round" />
            <path d="M150 82 L157 47 L131 67 Z" fill="#fecdd3" />
          </g>

          {/* Wolf Head Base with Fluffy Cheek Tufts */}
          <path
            d="M110 54 C138 54, 160 70, 164 95 L172 103 C174 106, 172 110, 167 111 L171 118 C173 122, 168 126, 162 125 C156 149, 136 164, 110 164 C84 164, 64 149, 58 125 C52 126, 47 122, 49 118 L53 111 C48 110, 46 106, 48 103 L56 95 C60 70, 82 54, 110 54 Z"
            fill="#64748b"
            stroke="#334155"
            strokeWidth="2.8"
            strokeLinejoin="round"
          />

          {/* Forehead Fur Tuft */}
          <path d="M101 56 C104 46, 111 44, 113 52 C117 46, 123 50, 120 58 C114 55, 106 55, 101 56 Z" fill="#64748b" stroke="#334155" strokeWidth="2.2" strokeLinejoin="round" />

          {/* Cream Facial Mask */}
          <path
            d="M110 90 C120 90, 128 98, 138 100 C150 102, 160 112, 160 124 C160 147, 138 162, 110 162 C82 162, 60 147, 60 124 C60 112, 70 102, 82 100 C92 98, 100 90, 110 90 Z"
            fill="#f8fafc"
          />

          {/* Eyebrows */}
          <path
            d="M78 80 Q88 74 98 79"
            fill="none"
            stroke="#f8fafc"
            strokeWidth="3.2"
            strokeLinecap="round"
          />
          <path
            d={isPeeking ? 'M122 82 Q132 74 142 78' : 'M122 79 Q132 74 142 80'}
            fill="none"
            stroke="#f8fafc"
            strokeWidth="3.2"
            strokeLinecap="round"
          />

          {/* Left Eye Socket & Cursor-Tracking Pupil */}
          <g>
            <ellipse cx="88" cy="100" rx="12.5" ry="13" fill="#ffffff" stroke="#e2e8f0" strokeWidth="1" />
            <g transform={`translate(${pupilX.toFixed(2)}, ${pupilY.toFixed(2)})`}>
              <circle cx="88" cy="100" r="6.8" fill="#0f172a" />
              <circle cx="90.5" cy="97.2" r="2.4" fill="#ffffff" />
              <circle cx="85.8" cy="102.4" r="1.2" fill="#ffffff" opacity="0.85" />
            </g>
          </g>

          {/* Right Eye Socket & Cursor-Tracking Pupil (Squints / "ti hí" in peek mode) */}
          <g>
            <ellipse cx="132" cy="100" rx="12.5" ry={isPeeking ? 6.2 : 13} fill="#ffffff" stroke="#e2e8f0" strokeWidth="1" />
            <g transform={`translate(${pupilX.toFixed(2)}, ${(isPeeking ? Math.max(1.5, pupilY * 0.45) : pupilY).toFixed(2)})`}>
              <circle cx="132" cy="100" r={isPeeking ? 5.0 : 6.8} fill="#0f172a" />
              <circle cx="134.0" cy="98.0" r="1.9" fill="#ffffff" />
            </g>
            {isPeeking && (
              <>
                <path d="M118 96 Q132 90 146 96 L146 85 L118 85 Z" fill="#64748b" />
                <path d="M119 96 Q132 92 145 96" fill="none" stroke="#334155" strokeWidth="2.4" strokeLinecap="round" />
                <path d="M120 106 Q132 109 144 106" fill="none" stroke="#334155" strokeWidth="2" strokeLinecap="round" />
              </>
            )}
          </g>

          {/* Rosy Cheeks */}
          <ellipse cx="72" cy="120" rx="9" ry="4.8" fill="#fda4af" opacity={isCovering || isPeeking ? 0.85 : 0.55} />
          <ellipse cx="148" cy="120" rx="9" ry="4.8" fill="#fda4af" opacity={isCovering || isPeeking ? 0.85 : 0.55} />

          {/* Round School Glasses (subtle parallax with gaze) */}
          <g transform={`translate(${(muzzleX * 0.45).toFixed(2)}, ${(muzzleY * 0.4).toFixed(2)})`} stroke="#0f172a" strokeWidth="2.8" fill="none" strokeLinecap="round">
            <circle cx="88" cy="100" r="16" fill="#ffffff" fillOpacity="0.08" />
            <circle cx="132" cy="100" r="16" fill="#ffffff" fillOpacity="0.08" />
            <path d="M104 99 Q110 95.5 116 99" />
            <path d="M62 98 L72 99" />
            <path d="M148 99 L158 98" />
          </g>

          {/* Nose & Mouth (subtle 3D parallax) */}
          <g transform={`translate(${muzzleX.toFixed(2)}, ${muzzleY.toFixed(2)})`}>
            <path d="M103 116 C103 112, 117 112, 117 116 C117 121, 113 125, 110 125 C107 125, 103 121, 103 116 Z" fill="#0f172a" />
            <ellipse cx="108" cy="115" rx="2.5" ry="1.1" fill="#64748b" />
            <line x1="110" y1="125" x2="110" y2="131" stroke="#0f172a" strokeWidth="2.2" strokeLinecap="round" />

            {isCovering ? (
              <path d="M101 134 Q110 139 119 134" fill="none" stroke="#0f172a" strokeWidth="2.4" strokeLinecap="round" />
            ) : isPeeking ? (
              <path d="M97 134 Q110 140 124 130" fill="none" stroke="#0f172a" strokeWidth="2.5" strokeLinecap="round" />
            ) : (
              <>
                <path d="M94 131 Q102 137 110 132 Q118 137 126 131" fill="none" stroke="#0f172a" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" />
                <path d="M97 133 C99 148, 121 148, 123 133 Q116 137 110 133 Q104 137 97 133 Z" fill="#9f1239" stroke="#0f172a" strokeWidth="2.1" strokeLinejoin="round" />
                <path d="M103 141 C106 137, 114 137, 117 141 C114 146, 106 146, 103 141 Z" fill="#fb7185" />
              </>
            )}
          </g>
        </g>

        {/* Organic Seamless Left Arm + Paw (always anchored to left shoulder at 56,186) */}
        <g>
          {/* Outer darker outline for soft sleeve contour */}
          <path d={leftArmPath} fill="none" stroke="#1e40af" strokeWidth="28" strokeLinecap="round" />
          {/* Main sweater sleeve seamlessly matching torso */}
          <path d={leftArmPath} fill="none" stroke={`url(#${sweaterId})`} strokeWidth="24" strokeLinecap="round" />
          {/* White shirt cuff ring near wrist */}
          <g transform={`translate(${frame.leftPawX.toFixed(1)}, ${frame.leftPawY.toFixed(1)}) rotate(${frame.leftPawRot.toFixed(1)})`}>
            <rect x="-13" y="8" width="26" height="8" rx="4" fill="#ffffff" stroke="#cbd5e1" strokeWidth="1.5" />
            {/* Fluffy Wolf Paw */}
            <ellipse cx="-10" cy="-14" rx="5.5" ry="9" fill="#64748b" stroke="#334155" strokeWidth="2.2" transform="rotate(-14 -10 -14)" />
            <ellipse cx="0" cy="-17" rx="5.8" ry="9.5" fill="#64748b" stroke="#334155" strokeWidth="2.2" />
            <ellipse cx="10" cy="-14" rx="5.5" ry="9" fill="#64748b" stroke="#334155" strokeWidth="2.2" transform="rotate(14 10 -14)" />
            <ellipse cx="0" cy="0" rx="18" ry="15.5" fill="#64748b" stroke="#334155" strokeWidth="2.4" />
            <ellipse cx="0" cy="2" rx="8.5" ry="6.5" fill="#fecdd3" />
            <circle cx="-8" cy="-10" r="2.4" fill="#fecdd3" />
            <circle cx="0" cy="-13" r="2.6" fill="#fecdd3" />
            <circle cx="8" cy="-10" r="2.4" fill="#fecdd3" />
          </g>
        </g>

        {/* Organic Seamless Right Arm + Paw (always anchored to right shoulder at 164,186) */}
        <g>
          <path d={rightArmPath} fill="none" stroke="#1e40af" strokeWidth="28" strokeLinecap="round" />
          <path d={rightArmPath} fill="none" stroke={`url(#${sweaterId})`} strokeWidth="24" strokeLinecap="round" />
          <g transform={`translate(${frame.rightPawX.toFixed(1)}, ${frame.rightPawY.toFixed(1)}) rotate(${frame.rightPawRot.toFixed(1)})`}>
            <rect x="-13" y="8" width="26" height="8" rx="4" fill="#ffffff" stroke="#cbd5e1" strokeWidth="1.5" />
            <ellipse cx="-10" cy="-14" rx="5.5" ry="9" fill="#64748b" stroke="#334155" strokeWidth="2.2" transform="rotate(-14 -10 -14)" />
            <ellipse cx="0" cy="-17" rx="5.8" ry="9.5" fill="#64748b" stroke="#334155" strokeWidth="2.2" />
            <ellipse cx="10" cy="-14" rx="5.5" ry="9" fill="#64748b" stroke="#334155" strokeWidth="2.2" transform="rotate(14 10 -14)" />
            <ellipse cx="0" cy="0" rx="18" ry="15.5" fill="#64748b" stroke="#334155" strokeWidth="2.4" />
            <ellipse cx="0" cy="2" rx="8.5" ry="6.5" fill="#fecdd3" />
            <circle cx="-8" cy="-10" r="2.4" fill="#fecdd3" />
            <circle cx="0" cy="-13" r="2.6" fill="#fecdd3" />
            <circle cx="8" cy="-10" r="2.4" fill="#fecdd3" />
          </g>
        </g>
      </g>
    </svg>
  );
}
