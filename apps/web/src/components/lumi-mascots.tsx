'use client';

import { useId } from 'react';

export type LumiMascotVariant = 'wolf' | 'owl' | 'fox' | 'cat';

interface LumiMascotProps {
  variant: LumiMascotVariant;
  size?: number;
  className?: string;
}

const MASCOT_LABELS: Record<LumiMascotVariant, string> = {
  wolf: 'Sói Lumi vẫy chào thân thiện',
  owl: 'Cú mèo học bá đang đọc sách',
  fox: 'Cáo trợ giảng Lumi AI',
  cat: 'Mèo mướp nhắc lịch học',
};

/**
 * Lightweight animated SVG school-vibe mascots for welcome banners, empty states, and AI Tutor.
 */
export function LumiMascot({ variant, size = 96, className = '' }: LumiMascotProps) {
  const uid = useId().replace(/:/g, '');
  const bgId = `lumi-mascot-bg-${variant}-${uid}`;

  if (variant === 'owl') {
    return (
      <svg
        xmlns="http://www.w3.org/2000/svg"
        viewBox="0 0 200 200"
        width={size}
        height={size}
        className={`lumi-mascot-svg ${className}`.trim()}
        role="img"
        aria-label={MASCOT_LABELS.owl}
      >
        <defs>
          <linearGradient id={bgId} x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stopColor="#f0f9ff" />
            <stop offset="100%" stopColor="#e0f2fe" />
          </linearGradient>
        </defs>
        <rect x="6" y="6" width="188" height="188" rx="40" fill={`url(#${bgId})`} />
        <g className="lumi-mascot-float">
          <ellipse cx="100" cy="108" rx="46" ry="50" fill="#6366f1" stroke="#312e81" strokeWidth="2.5" />
          <path d="M64 68 L54 46 L80 60 Z" fill="#4f46e5" stroke="#312e81" strokeWidth="2.5" strokeLinejoin="round" />
          <path d="M136 68 L146 46 L120 60 Z" fill="#4f46e5" stroke="#312e81" strokeWidth="2.5" strokeLinejoin="round" />
          <ellipse cx="100" cy="126" rx="30" ry="26" fill="#eef2ff" />
          <ellipse cx="56" cy="122" rx="11" ry="22" fill="#4f46e5" stroke="#312e81" strokeWidth="2.5" transform="rotate(14 56 122)" />
          <ellipse className="lumi-mascot-wing" cx="144" cy="122" rx="11" ry="22" fill="#4f46e5" stroke="#312e81" strokeWidth="2.5" transform="rotate(-14 144 122)" />
          <circle cx="82" cy="92" r="17" fill="#ffffff" stroke="#312e81" strokeWidth="2.5" />
          <circle cx="118" cy="92" r="17" fill="#ffffff" stroke="#312e81" strokeWidth="2.5" />
          <g className="lumi-mascot-blink">
            <circle cx="84" cy="92" r="7.5" fill="#0f172a" />
            <circle cx="86" cy="89" r="2.5" fill="#ffffff" />
            <circle cx="116" cy="92" r="7.5" fill="#0f172a" />
            <circle cx="118" cy="89" r="2.5" fill="#ffffff" />
          </g>
          <path d="M94 102 L106 102 L100 112 Z" fill="#f59e0b" stroke="#92400e" strokeWidth="2" strokeLinejoin="round" />
          <polygon points="100,36 134,48 100,58 66,48" fill="#1e293b" />
          <line x1="130" y1="50" x2="136" y2="66" stroke="#f59e0b" strokeWidth="2.5" strokeLinecap="round" />
          <circle cx="136" cy="68" r="3" fill="#f59e0b" />
        </g>
        <path d="M56 154 Q78 144 100 156 Q122 144 144 154 L144 176 Q122 166 100 176 Q78 166 56 176 Z" fill="#ffffff" stroke="#2563eb" strokeWidth="2.5" strokeLinejoin="round" />
        <path className="lumi-mascot-page" d="M100 156 Q116 144 134 150 L134 170 Q116 164 100 174 Z" fill="#dbeafe" stroke="#2563eb" strokeWidth="1.8" />
      </svg>
    );
  }

  if (variant === 'fox') {
    return (
      <svg
        xmlns="http://www.w3.org/2000/svg"
        viewBox="0 0 200 200"
        width={size}
        height={size}
        className={`lumi-mascot-svg ${className}`.trim()}
        role="img"
        aria-label={MASCOT_LABELS.fox}
      >
        <defs>
          <linearGradient id={bgId} x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stopColor="#f0fdfa" />
            <stop offset="100%" stopColor="#ccfbf1" />
          </linearGradient>
        </defs>
        <rect x="6" y="6" width="188" height="188" rx="40" fill={`url(#${bgId})`} />
        <g className="lumi-mascot-bulb">
          <circle cx="152" cy="46" r="14" fill="#fef08a" opacity="0.7" />
          <path d="M152 34 L155 43 L164 46 L155 49 L152 58 L149 49 L140 46 L149 43 Z" fill="#0d9488" />
        </g>
        <path className="lumi-mascot-tail" d="M134 158 C162 152, 174 132, 166 116 C154 114, 144 128, 134 142 Z" fill="#f97316" stroke="#9a3412" strokeWidth="2.5" strokeLinejoin="round" />
        <path d="M58 194 C60 156, 76 144, 100 144 C124 144, 140 156, 142 194 Z" fill="#f97316" stroke="#9a3412" strokeWidth="2.5" />
        <path d="M74 144 Q100 160 126 144 L128 160 Q100 174 72 160 Z" fill="#0d9488" />
        <g className="lumi-mascot-float">
          <path d="M62 84 L48 36 L88 60 Z" fill="#f97316" stroke="#9a3412" strokeWidth="2.5" strokeLinejoin="round" />
          <path d="M64 76 L56 48 L80 62 Z" fill="#ffedd5" />
          <path d="M138 84 L152 36 L112 60 Z" fill="#f97316" stroke="#9a3412" strokeWidth="2.5" strokeLinejoin="round" />
          <path d="M136 76 L144 48 L120 62 Z" fill="#ffedd5" />
          <path d="M52 102 C52 72, 74 58, 100 58 C126 58, 148 72, 148 102 C148 128, 124 144, 100 144 C76 144, 52 128, 52 102 Z" fill="#f97316" stroke="#9a3412" strokeWidth="2.5" />
          <path d="M54 108 C64 98, 84 106, 100 122 C116 106, 136 98, 146 108 C142 130, 122 142, 100 142 C78 142, 58 130, 54 108 Z" fill="#fff7ed" />
          <g className="lumi-mascot-blink">
            <circle cx="82" cy="96" r="6" fill="#0f172a" />
            <circle cx="84" cy="94" r="2" fill="#ffffff" />
            <circle cx="118" cy="96" r="6" fill="#0f172a" />
            <circle cx="120" cy="94" r="2" fill="#ffffff" />
          </g>
          <ellipse cx="70" cy="112" rx="7" ry="4" fill="#fda4af" opacity="0.6" />
          <ellipse cx="130" cy="112" rx="7" ry="4" fill="#fda4af" opacity="0.6" />
          <ellipse cx="100" cy="114" rx="5.5" ry="4" fill="#0f172a" />
          <path d="M90 124 Q100 132 110 124" fill="none" stroke="#0f172a" strokeWidth="2.5" strokeLinecap="round" />
        </g>
      </svg>
    );
  }

  if (variant === 'cat') {
    return (
      <svg
        xmlns="http://www.w3.org/2000/svg"
        viewBox="0 0 200 200"
        width={size}
        height={size}
        className={`lumi-mascot-svg ${className}`.trim()}
        role="img"
        aria-label={MASCOT_LABELS.cat}
      >
        <defs>
          <linearGradient id={bgId} x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stopColor="#fffbeb" />
            <stop offset="100%" stopColor="#fef3c7" />
          </linearGradient>
        </defs>
        <rect x="6" y="6" width="188" height="188" rx="40" fill={`url(#${bgId})`} />
        <path d="M46 194 C48 156, 70 144, 96 144 C122 144, 144 156, 146 194 Z" fill="#fbbf24" stroke="#92400e" strokeWidth="2.5" />
        <path d="M74 152 Q96 164 118 152 L118 194 L74 194 Z" fill="#fffbeb" />
        <g className="lumi-mascot-float">
          <path d="M58 84 L52 44 L86 64 Z" fill="#fbbf24" stroke="#92400e" strokeWidth="2.5" strokeLinejoin="round" />
          <path d="M62 76 L58 54 L78 66 Z" fill="#fecdd3" />
          <path d="M134 84 L140 44 L106 64 Z" fill="#fbbf24" stroke="#92400e" strokeWidth="2.5" strokeLinejoin="round" />
          <path d="M130 76 L134 54 L114 66 Z" fill="#fecdd3" />
          <ellipse cx="96" cy="100" rx="44" ry="39" fill="#fbbf24" stroke="#92400e" strokeWidth="2.5" />
          <path d="M96 62 L96 74 M86 64 L88 73 M106 64 L104 73" stroke="#b45309" strokeWidth="3" strokeLinecap="round" />
          <g className="lumi-mascot-blink">
            <path d="M72 98 Q80 90 88 98" fill="none" stroke="#0f172a" strokeWidth="3" strokeLinecap="round" />
            <path d="M104 98 Q112 90 120 98" fill="none" stroke="#0f172a" strokeWidth="3" strokeLinecap="round" />
          </g>
          <path d="M44 104 L62 106 M46 114 L62 112 M148 104 L130 106 M146 114 L130 112" stroke="#92400e" strokeWidth="2" strokeLinecap="round" />
          <polygon points="92,106 100,106 96,112" fill="#f43f5e" />
          <path d="M88 117 Q92 122 96 117 Q100 122 104 117" fill="none" stroke="#0f172a" strokeWidth="2.3" strokeLinecap="round" />
        </g>
        <g className="lumi-mascot-bell">
          <circle cx="158" cy="148" r="20" fill="#ffffff" stroke="#2563eb" strokeWidth="3" />
          <circle cx="144" cy="130" r="6" fill="#2563eb" />
          <circle cx="172" cy="130" r="6" fill="#2563eb" />
          <path d="M158 148 L158 137 M158 148 L166 151" stroke="#0f172a" strokeWidth="2.5" strokeLinecap="round" />
        </g>
      </svg>
    );
  }

  // Default: wolf
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 200 200"
      width={size}
      height={size}
      className={`lumi-mascot-svg ${className}`.trim()}
      role="img"
      aria-label={MASCOT_LABELS.wolf}
    >
      <defs>
        <linearGradient id={bgId} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stopColor="#eff6ff" />
          <stop offset="100%" stopColor="#dbeafe" />
        </linearGradient>
      </defs>
      <rect x="6" y="6" width="188" height="188" rx="40" fill={`url(#${bgId})`} />
      <path d="M44 194 C44 156, 68 142, 100 142 C132 142, 156 156, 156 194 Z" fill="#2563eb" />
      <path d="M80 144 L100 178 L120 144 Z" fill="#ffffff" />
      <path d="M95 152 L105 152 L108 182 L100 190 L92 182 Z" fill="#0f172a" />
      <g className="lumi-mascot-wave">
        <path d="M142 172 L164 138 L178 146 L154 182 Z" fill="#2563eb" />
        <circle cx="172" cy="130" r="13" fill="#64748b" stroke="#334155" strokeWidth="2.5" />
        <circle cx="172" cy="131" r="6" fill="#fecdd3" />
      </g>
      <g className="lumi-mascot-float">
        <path d="M62 82 L52 38 L86 58 Z" fill="#64748b" stroke="#334155" strokeWidth="2.5" strokeLinejoin="round" />
        <path d="M64 74 L58 46 L80 61 Z" fill="#fecdd3" />
        <g className="lumi-mascot-ear">
          <path d="M138 82 L148 38 L114 58 Z" fill="#64748b" stroke="#334155" strokeWidth="2.5" strokeLinejoin="round" />
          <path d="M136 74 L142 46 L120 61 Z" fill="#fecdd3" />
        </g>
        <ellipse cx="100" cy="96" rx="46" ry="44" fill="#64748b" stroke="#334155" strokeWidth="2.5" />
        <path d="M100 84 C118 84, 140 96, 140 112 C140 130, 122 140, 100 140 C78 140, 60 130, 60 112 C60 96, 82 84, 100 84 Z" fill="#f8fafc" />
        <g className="lumi-mascot-blink">
          <circle cx="82" cy="92" r="6" fill="#0f172a" />
          <circle cx="84" cy="90" r="2" fill="#ffffff" />
          <circle cx="118" cy="92" r="6" fill="#0f172a" />
          <circle cx="120" cy="90" r="2" fill="#ffffff" />
        </g>
        <g stroke="#0f172a" strokeWidth="2.5" fill="none">
          <circle cx="82" cy="92" r="13" />
          <circle cx="118" cy="92" r="13" />
          <path d="M95 92 Q100 88 105 92" />
        </g>
        <ellipse cx="100" cy="106" rx="6" ry="4.5" fill="#0f172a" />
        <path d="M88 116 Q100 128 112 116" fill="#fb7185" stroke="#0f172a" strokeWidth="2.2" strokeLinecap="round" />
      </g>
    </svg>
  );
}
