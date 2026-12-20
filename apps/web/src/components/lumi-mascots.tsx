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
    const furId = `lumi-fox-fur-${uid}`;
    const vestId = `lumi-fox-vest-${uid}`;
    const clipId = `lumi-fox-clip-${uid}`;
    return (
      <svg
        xmlns="http://www.w3.org/2000/svg"
        viewBox="0 0 220 220"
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
          <linearGradient id={furId} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#fb923c" />
            <stop offset="100%" stopColor="#ea580c" />
          </linearGradient>
          <linearGradient id={vestId} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#0d9488" />
            <stop offset="100%" stopColor="#0f766e" />
          </linearGradient>
          <clipPath id={clipId}>
            <rect x="4" y="4" width="212" height="212" rx="48" />
          </clipPath>
        </defs>

        <g clipPath={`url(#${clipId})`}>
          {/* Soft Mint-Teal Background */}
          <rect x="4" y="4" width="212" height="212" rx="48" fill={`url(#${bgId})`} />
          <circle cx="110" cy="116" r="88" fill="#ffffff" opacity="0.58" />

          {/* Glowing Idea Sparkle */}
          <g className="lumi-mascot-bulb">
            <circle cx="174" cy="48" r="14" fill="#fef08a" opacity="0.65" />
            <path d="M174 36 L177 45 L186 48 L177 51 L174 60 L171 51 L162 48 L171 45 Z" fill="#0d9488" />
          </g>
          <circle cx="38" cy="54" r="3.5" fill="#5eead4" opacity="0.85" />

          {/* Wagging Fluffy Fox Tail with Cream Tip */}
          <g className="lumi-mascot-tail">
            <path
              d="M148 176 C178 168, 198 144, 192 118 C178 112, 162 126, 148 152 Z"
              fill={`url(#${furId})`}
              stroke="#9a3412"
              strokeWidth="2.6"
              strokeLinejoin="round"
            />
            <path
              d="M180 120 C186 116, 192 118, 193 128 C186 132, 180 128, 174 126 Z"
              fill="#fff7ed"
            />
          </g>

          {/* Torso & Smooth Rounded Shoulders (Teal Lumi AI Tutor Sweater) */}
          <path
            d="M44 222 C46 176, 70 156, 110 156 C150 156, 174 176, 176 222 Z"
            fill={`url(#${vestId})`}
          />
          {/* Curved Seamless Arms resting politely */}
          <path
            d="M58 184 Q42 198, 48 220"
            fill="none"
            stroke="#115e59"
            strokeWidth="24"
            strokeLinecap="round"
          />
          <path
            d="M58 184 Q42 198, 48 220"
            fill="none"
            stroke={`url(#${vestId})`}
            strokeWidth="20"
            strokeLinecap="round"
          />
          <path
            d="M162 184 Q178 198, 172 220"
            fill="none"
            stroke="#115e59"
            strokeWidth="24"
            strokeLinecap="round"
          />
          <path
            d="M162 184 Q178 198, 172 220"
            fill="none"
            stroke={`url(#${vestId})`}
            strokeWidth="20"
            strokeLinecap="round"
          />

          {/* Shirt V-Neck, Collar & Tie */}
          <path d="M88 158 L110 198 L132 158 Z" fill="#ffffff" />
          <path d="M88 158 L100 179 L110 168 Z" fill="#f1f5f9" stroke="#cbd5e1" strokeWidth="1.2" strokeLinejoin="round" />
          <path d="M132 158 L120 179 L110 168 Z" fill="#f1f5f9" stroke="#cbd5e1" strokeWidth="1.2" strokeLinejoin="round" />
          <path d="M104 167 L116 167 L119 202 L110 212 L101 202 Z" fill="#0f172a" />
          <path d="M103 183 L117 178 L118 184 L102 189 Z" fill="#5eead4" />
          {/* Lumi AI Star Pin */}
          <circle cx="142" cy="186" r="7.5" fill="#ffffff" />
          <path d="M142 180 L143.7 184.3 L148 186 L143.7 187.7 L142 192 L140.3 187.7 L136 186 L140.3 184.3 Z" fill="#0d9488" />
          {/* Neck Shadow */}
          <ellipse cx="110" cy="160" rx="20" ry="7" fill="#e2e8f0" />

          {/* Fox Head Group */}
          <g className="lumi-mascot-float">
            {/* Tall Pointed Left Fox Ear with Dark Tip */}
            <path d="M68 92 L50 32 C49 27, 56 24, 61 29 L96 63 Z" fill={`url(#${furId})`} stroke="#9a3412" strokeWidth="2.6" strokeLinejoin="round" />
            <path d="M53 45 L50 32 C49 27, 56 24, 61 29 L68 36 Z" fill="#431407" />
            <path d="M70 82 L61 46 L88 67 Z" fill="#ffedd5" />

            {/* Tall Pointed Right Fox Ear with Dark Tip & Subtle Twitch */}
            <g className="lumi-mascot-ear">
              <path d="M152 92 L170 32 C171 27, 164 24, 159 29 L124 63 Z" fill={`url(#${furId})`} stroke="#9a3412" strokeWidth="2.6" strokeLinejoin="round" />
              <path d="M167 45 L170 32 C171 27, 164 24, 159 29 L152 36 Z" fill="#431407" />
              <path d="M150 82 L159 46 L132 67 Z" fill="#ffedd5" />
            </g>

            {/* Fox Head Base with Fluffy Pointed Cheek Tufts */}
            <path
              d="M110 56 C138 56, 159 71, 164 95 L175 104 C178 107, 175 112, 169 113 L174 121 C176 125, 170 129, 162 127 C154 150, 134 164, 110 164 C86 164, 66 150, 58 127 C50 129, 44 125, 46 121 L51 113 C45 112, 42 107, 45 104 L56 95 C61 71, 82 56, 110 56 Z"
              fill={`url(#${furId})`}
              stroke="#9a3412"
              strokeWidth="2.6"
              strokeLinejoin="round"
            />

            {/* Forehead Fluffy Fur Tuft */}
            <path d="M101 58 C104 47, 111 45, 113 53 C117 47, 123 51, 120 59 C114 56, 106 56, 101 58 Z" fill="#fb923c" stroke="#9a3412" strokeWidth="2" strokeLinejoin="round" />

            {/* Classic Fox Cream Cheek & Muzzle Mask */}
            <path
              d="M110 100 C122 100, 132 104, 144 104 C156 104, 163 114, 161 126 C155 148, 135 162, 110 162 C85 162, 65 148, 59 126 C57 114, 64 104, 76 104 C88 104, 98 100, 110 100 Z"
              fill="#fff7ed"
            />

            {/* Cute Eyebrows */}
            <path d="M78 81 Q88 75 98 80" fill="none" stroke="#fff7ed" strokeWidth="3.2" strokeLinecap="round" />
            <path d="M122 80 Q132 75 142 81" fill="none" stroke="#fff7ed" strokeWidth="3.2" strokeLinecap="round" />

            {/* Expressive Eyes with Dual Highlights & Soft Blink */}
            <g className="lumi-mascot-blink">
              <ellipse cx="88" cy="100" rx="11.5" ry="12.5" fill="#ffffff" stroke="#fed7aa" strokeWidth="1" />
              <circle cx="89" cy="100" r="6.5" fill="#0f172a" />
              <circle cx="91.2" cy="97.4" r="2.3" fill="#ffffff" />
              <circle cx="86.6" cy="102.3" r="1.1" fill="#ffffff" opacity="0.85" />

              <ellipse cx="132" cy="100" rx="11.5" ry="12.5" fill="#ffffff" stroke="#fed7aa" strokeWidth="1" />
              <circle cx="133" cy="100" r="6.5" fill="#0f172a" />
              <circle cx="135.2" cy="97.4" r="2.3" fill="#ffffff" />
              <circle cx="130.6" cy="102.3" r="1.1" fill="#ffffff" opacity="0.85" />
            </g>

            {/* Rosy Cheeks */}
            <ellipse cx="71" cy="120" rx="8.5" ry="4.5" fill="#fda4af" opacity="0.6" />
            <ellipse cx="149" cy="120" rx="8.5" ry="4.5" fill="#fda4af" opacity="0.6" />

            {/* Stylish Round Tutor Glasses */}
            <g stroke="#0f172a" strokeWidth="2.5" fill="none" strokeLinecap="round">
              <circle cx="88" cy="100" r="15.5" fill="#ffffff" fillOpacity="0.08" />
              <circle cx="132" cy="100" r="15.5" fill="#ffffff" fillOpacity="0.08" />
              <path d="M103.5 99 Q110 95.5 116.5 99" />
              <path d="M62 98 L72.5 99" />
              <path d="M147.5 99 L158 98" />
            </g>

            {/* Delicate Fox Nose & Warm Smile */}
            <path d="M103 116 C103 112, 117 112, 117 116 C117 121, 113 125, 110 125 C107 125, 103 121, 103 116 Z" fill="#0f172a" />
            <ellipse cx="108" cy="115" rx="2.4" ry="1.1" fill="#64748b" />
            <line x1="110" y1="125" x2="110" y2="131" stroke="#0f172a" strokeWidth="2.2" strokeLinecap="round" />
            <path d="M95 131 Q102.5 137 110 132 Q117.5 137 125 131" fill="none" stroke="#0f172a" strokeWidth="2.3" strokeLinecap="round" strokeLinejoin="round" />
            <path d="M98 133 C100 146, 120 146, 122 133 Q116 137 110 133 Q104 137 98 133 Z" fill="#9f1239" stroke="#0f172a" strokeWidth="2" strokeLinejoin="round" />
            <path d="M104 140 C106.5 136.5, 113.5 136.5, 116 140 C113.5 144.5, 106.5 144.5, 104 140 Z" fill="#fb7185" />
          </g>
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
