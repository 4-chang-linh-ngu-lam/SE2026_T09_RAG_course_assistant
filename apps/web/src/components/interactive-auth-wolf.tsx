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

/**
 * Interactive Lumi wolf mascot for authentication screens:
 * - Tracks pointer movement with eyes, glasses, and subtle head tilt.
 * - Covers both eyes with both paws while entering a hidden password.
 * - Lowers one paw slightly and squints ("ti hí") when password visibility is toggled on.
 */
export function InteractiveAuthWolf({
  state,
  typingProgress = 0.5,
  size = 112,
  className = '',
}: InteractiveAuthWolfProps) {
  const uid = useId().replace(/:/g, '');
  const bgId = `auth-wolf-bg-${uid}`;
  const clipId = `auth-wolf-clip-${uid}`;
  const svgRef = useRef<SVGSVGElement>(null);
  const [gaze, setGaze] = useState({ x: 0, y: 0 });
  const pointerActiveRef = useRef(false);

  // Follow cursor across the window (throttled via requestAnimationFrame)
  useEffect(() => {
    if (typeof window === 'undefined') return;
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (reduced) return;

    let rafId = 0;
    let latestX = 0;
    let latestY = 0;

    const updateFromPointer = () => {
      rafId = 0;
      const svg = svgRef.current;
      if (!svg) return;
      const rect = svg.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const cx = rect.left + rect.width / 2;
      const cy = rect.top + rect.height / 2;
      const dx = latestX - cx;
      const dy = latestY - cy;
      const dist = Math.hypot(dx, dy);
      const maxDist = Math.max(window.innerWidth, window.innerHeight) * 0.42 || 360;
      const strength = Math.min(1, dist / maxDist);
      const angle = Math.atan2(dy, dx);
      setGaze({
        x: Math.cos(angle) * strength,
        y: Math.sin(angle) * strength,
      });
    };

    const handleMove = (e: PointerEvent) => {
      pointerActiveRef.current = true;
      latestX = e.clientX;
      latestY = e.clientY;
      if (!rafId) {
        rafId = window.requestAnimationFrame(updateFromPointer);
      }
    };

    const handleLeave = () => {
      pointerActiveRef.current = false;
      setGaze({ x: 0, y: 0 });
    };

    window.addEventListener('pointermove', handleMove, { passive: true });
    document.addEventListener('pointerleave', handleLeave);

    return () => {
      window.removeEventListener('pointermove', handleMove);
      document.removeEventListener('pointerleave', handleLeave);
      if (rafId) window.cancelAnimationFrame(rafId);
    };
  }, []);

  // Shift gaze smoothly along the username input while actively typing
  useEffect(() => {
    if (state === 'typing') {
      pointerActiveRef.current = false;
      const clamped = Math.max(0, Math.min(1, typingProgress));
      setGaze({ x: (clamped - 0.5) * 1.4, y: 0.72 });
    } else if (state === 'peek') {
      setGaze({ x: 0.25, y: 0.78 });
    } else if (state === 'cover-eyes') {
      setGaze({ x: 0, y: 0.2 });
    }
  }, [state, typingProgress]);

  const isCovering = state === 'cover-eyes';
  const isPeeking = state === 'peek';

  // Compute smooth eye, muzzle, and head offsets
  const eyeX = isCovering ? 0 : gaze.x * 5.2;
  const eyeY = isCovering ? 0 : gaze.y * 3.8;
  const headX = isCovering ? 0 : gaze.x * 3.5;
  const headY = isCovering ? 3 : gaze.y * 2.5;
  const headTilt = isCovering ? 0 : isPeeking ? 4 : gaze.x * 4.5;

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
        <clipPath id={clipId}>
          <rect x="6" y="6" width="208" height="208" rx="46" />
        </clipPath>
      </defs>

      <g clipPath={`url(#${clipId})`}>
        {/* Soft Sky Background */}
        <rect x="6" y="6" width="208" height="208" rx="46" fill={`url(#${bgId})`} />
        <circle cx="110" cy="116" r="84" fill="#ffffff" opacity="0.55" />

        {/* Subtle Sparkle Accents */}
        <path d="M36 48 L39 55 L46 58 L39 61 L36 68 L33 61 L26 58 L33 55 Z" fill="#93c5fd" opacity="0.85" />
        <circle cx="182" cy="52" r="3.5" fill="#60a5fa" opacity="0.7" />

        {/* Body & School Uniform */}
        <path d="M46 218 C48 174, 74 156, 110 156 C146 156, 172 174, 174 218 Z" fill="#2563eb" />
        <path d="M88 158 L110 196 L132 158 Z" fill="#ffffff" />
        <path d="M104 167 L116 167 L119 200 L110 210 L101 200 Z" fill="#0f172a" />
        <path d="M103 182 L117 177 L118 184 L102 189 Z" fill="#60a5fa" />

        {/* Head Group (follows cursor gently) */}
        <g
          className="auth-wolf-head"
          style={{
            transform: `translate(${headX.toFixed(2)}px, ${headY.toFixed(2)}px) rotate(${headTilt.toFixed(2)}deg)`,
          }}
        >
          {/* Left Ear */}
          <g className="auth-wolf-ear-left">
            <path d="M68 92 L55 40 C54 35, 60 32, 65 36 L96 64 Z" fill="#64748b" stroke="#334155" strokeWidth="2.8" strokeLinejoin="round" />
            <path d="M70 82 L63 49 L89 67 Z" fill="#fecdd3" />
          </g>

          {/* Right Ear */}
          <g className="auth-wolf-ear-right">
            <path d="M152 92 L165 40 C166 35, 160 32, 155 36 L124 64 Z" fill="#64748b" stroke="#334155" strokeWidth="2.8" strokeLinejoin="round" />
            <path d="M150 82 L157 49 L131 67 Z" fill="#fecdd3" />
          </g>

          {/* Wolf Head Base with Fluffy Cheeks */}
          <path
            d="M110 56 C138 56, 160 72, 164 96 L172 104 C174 107, 172 111, 167 112 L171 119 C173 123, 168 127, 162 126 C156 150, 136 164, 110 164 C84 164, 64 150, 58 126 C52 127, 47 123, 49 119 L53 112 C48 111, 46 107, 48 104 L56 96 C60 72, 82 56, 110 56 Z"
            fill="#64748b"
            stroke="#334155"
            strokeWidth="2.8"
            strokeLinejoin="round"
          />

          {/* Forehead Fur Tuft */}
          <path d="M101 58 C104 48, 111 46, 113 54 C117 48, 123 52, 120 60 C114 57, 106 57, 101 58 Z" fill="#64748b" stroke="#334155" strokeWidth="2.2" strokeLinejoin="round" />

          {/* White Facial Mask */}
          <path
            d="M110 92 C120 92, 128 100, 138 102 C150 104, 160 113, 160 125 C160 147, 138 162, 110 162 C82 162, 60 147, 60 125 C60 113, 70 104, 82 102 C92 100, 100 92, 110 92 Z"
            fill="#f8fafc"
          />

          {/* Eyebrows */}
          <path
            className="auth-wolf-brow-left"
            d="M78 82 Q88 76 98 81"
            fill="none"
            stroke="#f8fafc"
            strokeWidth="3.2"
            strokeLinecap="round"
          />
          <path
            className="auth-wolf-brow-right"
            d={isPeeking ? 'M122 83 Q132 75 142 79' : 'M122 81 Q132 76 142 82'}
            fill="none"
            stroke="#f8fafc"
            strokeWidth="3.2"
            strokeLinecap="round"
          />

          {/* Left Eye Socket & Tracking Pupil */}
          <g className="auth-wolf-eye-left">
            <ellipse cx="88" cy="100" rx="11.5" ry="12" fill="#ffffff" stroke="#e2e8f0" strokeWidth="1" />
            <g
              className="auth-wolf-pupil"
              style={{ transform: `translate(${eyeX.toFixed(2)}px, ${eyeY.toFixed(2)}px)` }}
            >
              <circle cx="88" cy="100" r="6.4" fill="#0f172a" />
              <circle cx="90.2" cy="97.5" r="2.2" fill="#ffffff" />
              <circle cx="85.8" cy="102.2" r="1.1" fill="#ffffff" opacity="0.8" />
            </g>
          </g>

          {/* Right Eye Socket & Tracking Pupil (Squints / "ti hí" in peek mode!) */}
          <g className="auth-wolf-eye-right">
            <ellipse cx="132" cy="100" rx="11.5" ry={isPeeking ? 6.2 : 12} fill="#ffffff" stroke="#e2e8f0" strokeWidth="1" />
            <g
              className="auth-wolf-pupil"
              style={{ transform: `translate(${eyeX.toFixed(2)}px, ${(isPeeking ? 1.8 : eyeY).toFixed(2)}px)` }}
            >
              <circle cx="132" cy="100" r={isPeeking ? 4.8 : 6.4} fill="#0f172a" />
              <circle cx="133.8" cy="98.2" r="1.8" fill="#ffffff" />
            </g>
            {/* Upper & lower squinting eyelids when peeking ("ti hí mắt") */}
            {isPeeking && (
              <>
                <path d="M119 96 Q132 91 145 96 L145 87 L119 87 Z" fill="#64748b" />
                <path d="M120 96 Q132 93 144 96" fill="none" stroke="#334155" strokeWidth="2.4" strokeLinecap="round" />
                <path d="M121 105 Q132 108 143 105" fill="none" stroke="#334155" strokeWidth="2" strokeLinecap="round" />
              </>
            )}
          </g>

          {/* Rosy Cheeks (extra rosy when covering or peeking) */}
          <ellipse cx="72" cy="120" rx="8.5" ry="4.5" fill="#fda4af" opacity={isCovering || isPeeking ? 0.8 : 0.55} />
          <ellipse cx="148" cy="120" rx="8.5" ry="4.5" fill="#fda4af" opacity={isCovering || isPeeking ? 0.8 : 0.55} />

          {/* Round School Glasses */}
          <g stroke="#0f172a" strokeWidth="2.8" fill="none" strokeLinecap="round">
            <circle cx="88" cy="100" r="15.5" fill="#ffffff" fillOpacity="0.08" />
            <circle cx="132" cy="100" r="15.5" fill="#ffffff" fillOpacity="0.08" />
            <path d="M103.5 99 Q110 95.5 116.5 99" />
            <path d="M62 98 L72.5 99" />
            <path d="M147.5 99 L158 98" />
          </g>

          {/* Nose & Mouth (shifts slightly with gaze for 3D depth) */}
          <g
            className="auth-wolf-muzzle"
            style={{ transform: `translate(${(eyeX * 0.35).toFixed(2)}px, ${(eyeY * 0.25).toFixed(2)}px)` }}
          >
            <path d="M103 116 C103 112, 117 112, 117 116 C117 121, 113 125, 110 125 C107 125, 103 121, 103 116 Z" fill="#0f172a" />
            <ellipse cx="108" cy="115" rx="2.5" ry="1.1" fill="#64748b" />
            <line x1="110" y1="125" x2="110" y2="131" stroke="#0f172a" strokeWidth="2.2" strokeLinecap="round" />

            {isCovering ? (
              /* Shy closed "o" / gentle curve while covering eyes */
              <path d="M101 134 Q110 139 119 134" fill="none" stroke="#0f172a" strokeWidth="2.4" strokeLinecap="round" />
            ) : isPeeking ? (
              /* Cheeky lopsided smirk while peeking! */
              <path d="M97 134 Q110 140 124 130" fill="none" stroke="#0f172a" strokeWidth="2.5" strokeLinecap="round" />
            ) : (
              /* Big cheerful open smile */
              <>
                <path d="M94 131 Q102 137 110 132 Q118 137 126 131" fill="none" stroke="#0f172a" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" />
                <path d="M97 133 C99 148, 121 148, 123 133 Q116 137 110 133 Q104 137 97 133 Z" fill="#9f1239" stroke="#0f172a" strokeWidth="2.1" strokeLinejoin="round" />
                <path d="M103 141 C106 137, 114 137, 117 141 C114 146, 106 146, 103 141 Z" fill="#fb7185" />
              </>
            )}
          </g>
        </g>

        {/* Left Paw — rests low when idle/typing, rises to cover left eye on cover-eyes & peek */}
        <g className="auth-wolf-paw auth-wolf-paw-left">
          {/* Sleeve / Arm */}
          <path d="M40 232 L58 176 L84 184 L68 238 Z" fill="#2563eb" stroke="#1e40af" strokeWidth="2" strokeLinejoin="round" />
          {/* White cuff */}
          <path d="M56 179 L85 188 L88 180 L59 171 Z" fill="#ffffff" stroke="#cbd5e1" strokeWidth="1.5" />
          {/* Fluffy Wolf Paw */}
          <g transform="translate(76, 166) rotate(16)">
            <ellipse cx="-10" cy="-14" rx="5.5" ry="9" fill="#64748b" stroke="#334155" strokeWidth="2.2" transform="rotate(-14 -10 -14)" />
            <ellipse cx="0" cy="-17" rx="5.8" ry="9.5" fill="#64748b" stroke="#334155" strokeWidth="2.2" />
            <ellipse cx="10" cy="-14" rx="5.5" ry="9" fill="#64748b" stroke="#334155" strokeWidth="2.2" transform="rotate(14 10 -14)" />
            <ellipse cx="0" cy="0" rx="18" ry="16" fill="#64748b" stroke="#334155" strokeWidth="2.4" />
            <ellipse cx="0" cy="2" rx="8.5" ry="6.8" fill="#fecdd3" />
            <circle cx="-8" cy="-10" r="2.4" fill="#fecdd3" />
            <circle cx="0" cy="-13" r="2.6" fill="#fecdd3" />
            <circle cx="8" cy="-10" r="2.4" fill="#fecdd3" />
          </g>
        </g>

        {/* Right Paw — rests low when idle/typing, covers right eye on cover-eyes, lowers slightly to peek! */}
        <g className="auth-wolf-paw auth-wolf-paw-right">
          {/* Sleeve / Arm */}
          <path d="M180 232 L162 176 L136 184 L152 238 Z" fill="#2563eb" stroke="#1e40af" strokeWidth="2" strokeLinejoin="round" />
          {/* White cuff */}
          <path d="M164 179 L135 188 L132 180 L161 171 Z" fill="#ffffff" stroke="#cbd5e1" strokeWidth="1.5" />
          {/* Fluffy Wolf Paw */}
          <g transform="translate(144, 166) rotate(-16)">
            <ellipse cx="-10" cy="-14" rx="5.5" ry="9" fill="#64748b" stroke="#334155" strokeWidth="2.2" transform="rotate(-14 -10 -14)" />
            <ellipse cx="0" cy="-17" rx="5.8" ry="9.5" fill="#64748b" stroke="#334155" strokeWidth="2.2" />
            <ellipse cx="10" cy="-14" rx="5.5" ry="9" fill="#64748b" stroke="#334155" strokeWidth="2.2" transform="rotate(14 10 -14)" />
            <ellipse cx="0" cy="0" rx="18" ry="16" fill="#64748b" stroke="#334155" strokeWidth="2.4" />
            <ellipse cx="0" cy="2" rx="8.5" ry="6.8" fill="#fecdd3" />
            <circle cx="-8" cy="-10" r="2.4" fill="#fecdd3" />
            <circle cx="0" cy="-13" r="2.6" fill="#fecdd3" />
            <circle cx="8" cy="-10" r="2.4" fill="#fecdd3" />
          </g>
        </g>
      </g>
    </svg>
  );
}
