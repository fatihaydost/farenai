import type { ReactNode } from "react";

export interface IconProps {
  readonly className?: string;
  readonly size?: number;
}

interface IconSvgProps extends IconProps {
  readonly strokeWidth?: number;
  readonly children: ReactNode;
}

function IconSvg({
  className,
  size = 16,
  strokeWidth = 1.75,
  children,
}: IconSvgProps) {
  const mergedClass =
    className !== undefined && className.trim().length > 0
      ? `i ${className.trim()}`
      : "i";

  return (
    <svg
      className={mergedClass}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={strokeWidth}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {children}
    </svg>
  );
}

export function CheckCircleIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <circle cx="12" cy="12" r="9" />
      <path d="M8.5 12.5l2.5 2.5 4.5-5" />
    </IconSvg>
  );
}

export function AlertTriangleIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M12 3.8 2.6 20h18.8z" />
      <path d="M12 10v4.5" />
      <path d="M12 17.2h.01" />
    </IconSvg>
  );
}

export function AlertOctagonIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <polygon points="7.86 3 16.14 3 21 7.86 21 16.14 16.14 21 7.86 21 3 16.14 3 7.86 7.86 3" />
      <path d="M12 8v4.5" />
      <path d="M12 16h.01" />
    </IconSvg>
  );
}

export function ClockIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7.5V12l3 2" />
    </IconSvg>
  );
}

export function RefreshIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M20 12a8 8 0 1 1-2.4-5.7" />
      <path d="M20 4v5h-5" />
    </IconSvg>
  );
}

export function SearchIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <circle cx="11" cy="11" r="6.5" />
      <path d="M20 20l-4.2-4.2" />
    </IconSvg>
  );
}

export function ExternalLinkIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M14 4h6v6" />
      <path d="M20 4l-9 9" />
      <path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5" />
    </IconSvg>
  );
}

export function ChevronDownIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M6 9l6 6 6-6" />
    </IconSvg>
  );
}

export function ChevronRightIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M9 6l6 6-6 6" />
    </IconSvg>
  );
}

export function ArrowLeftIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M19 12H5" />
      <path d="M11 6l-6 6 6 6" />
    </IconSvg>
  );
}

export function MenuIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M5 9h14" />
      <path d="M5 15h9" />
    </IconSvg>
  );
}

export function ArrowRightIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M5 12h14" />
      <path d="M13 6l6 6-6 6" />
    </IconSvg>
  );
}

export function MinusCircleIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <circle cx="12" cy="12" r="9" />
      <path d="M8 12h8" />
    </IconSvg>
  );
}

export function LayersIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M12 3 3 8l9 5 9-5z" />
      <path d="M3 13l9 5 9-5" />
    </IconSvg>
  );
}

export function FlagIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M5 21V4" />
      <path d="M5 4h11l-2 4 2 4H5" />
    </IconSvg>
  );
}

export function InboxIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M3 13h5l1.5 3h5l1.5-3h5" />
      <path d="M5.5 5h13L21 13v6H3v-6z" />
    </IconSvg>
  );
}

export function WifiOffIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M3 3l18 18" />
      <path d="M5 12.6a10 10 0 0 1 4.3-2.4" />
      <path d="M14.7 10.2A10 10 0 0 1 19 12.6" />
      <path d="M8.5 16a5 5 0 0 1 7 0" />
      <path d="M12 19.5h.01" />
    </IconSvg>
  );
}

export function PlusIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M12 5v14" />
      <path d="M5 12h14" />
    </IconSvg>
  );
}

export function CompassIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <circle cx="12" cy="12" r="9" />
      <polygon points="15.8 8.2 13.7 13.7 8.2 15.8 10.3 10.3 15.8 8.2" />
    </IconSvg>
  );
}

export function ShieldCheckIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M12 3 5 6v6c0 4.5 3 7.8 7 9 4-1.2 7-4.5 7-9V6l-7-3z" />
      <path d="M9 12.2l2 2 4-4.2" />
    </IconSvg>
  );
}

export function SunIcon(props: IconProps) {
  return (
    <IconSvg {...props} strokeWidth={1.5}>
      <circle cx="12" cy="12" r="4" />
      <path d="M12 3v1.5M12 19.5V21M3 12h1.5M19.5 12H21M5.6 5.6l1.1 1.1M17.3 17.3l1.1 1.1M5.6 18.4l1.1-1.1M17.3 6.7l1.1-1.1" />
    </IconSvg>
  );
}

export function BellIcon(props: IconProps) {
  return (
    <IconSvg {...props} strokeWidth={1.5}>
      <path d="M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9" />
      <path d="M10.3 21a2 2 0 0 0 3.4 0" />
    </IconSvg>
  );
}

export function RadarIcon(props: IconProps) {
  return (
    <IconSvg {...props} strokeWidth={1.5}>
      <circle cx="12" cy="12" r="9" />
      <circle cx="12" cy="12" r="5" />
      <circle cx="12" cy="12" r="1.5" />
      <path d="M12 12l6.4-6.4" />
    </IconSvg>
  );
}

export function ThumbsUpIcon(props: IconProps) {
  return (
    <IconSvg {...props} strokeWidth={1.5}>
      <path d="M7 10v11" />
      <path d="M14.5 9V5.2a2.2 2.2 0 0 0-2.2-2.2l-3.8 7v11h8.8a2 2 0 0 0 2-1.7l1.2-7.3a2 2 0 0 0-2-2.3h-4z" />
      <path d="M7 10H4a1 1 0 0 0-1 1v9a1 1 0 0 0 1 1h3" />
    </IconSvg>
  );
}

export function ThumbsDownIcon(props: IconProps) {
  return (
    <IconSvg {...props} strokeWidth={1.5}>
      <path d="M17 14V3" />
      <path d="M9.5 15v3.8a2.2 2.2 0 0 0 2.2 2.2l3.8-7V3H6.7a2 2 0 0 0-2 1.7L3.5 12a2 2 0 0 0 2 2.3h4z" />
      <path d="M17 14h3a1 1 0 0 0 1-1V4a1 1 0 0 0-1-1h-3" />
    </IconSvg>
  );
}

export function SparklesIcon(props: IconProps) {
  return (
    <IconSvg {...props} strokeWidth={1.5}>
      <path d="M12 3l1.8 4.9L19 9.5l-5.2 1.6L12 16l-1.8-4.9L5 9.5l5.2-1.6z" />
      <path d="M19 15l.7 1.8 1.8.7-1.8.7-.7 1.8-.7-1.8-1.8-.7 1.8-.7z" />
    </IconSvg>
  );
}

export function PauseIcon(props: IconProps) {
  return (
    <IconSvg {...props} strokeWidth={1.5}>
      <rect x="6" y="5" width="4" height="14" rx="1" />
      <rect x="14" y="5" width="4" height="14" rx="1" />
    </IconSvg>
  );
}

export function PlayIcon(props: IconProps) {
  return (
    <IconSvg {...props} strokeWidth={1.5}>
      <polygon points="7 5 19 12 7 19 7 5" />
    </IconSvg>
  );
}

export function ActivityIcon(props: IconProps) {
  return (
    <IconSvg {...props} strokeWidth={1.6}>
      <polyline points="22 12 18 12 15 20 9 4 6 12 2 12" />
    </IconSvg>
  );
}

export function SlidersIcon(props: IconProps) {
  return (
    <IconSvg {...props} strokeWidth={1.6}>
      <line x1="4" y1="21" x2="4" y2="14" />
      <line x1="4" y1="10" x2="4" y2="3" />
      <line x1="12" y1="21" x2="12" y2="12" />
      <line x1="12" y1="8" x2="12" y2="3" />
      <line x1="20" y1="21" x2="20" y2="16" />
      <line x1="20" y1="12" x2="20" y2="3" />
      <line x1="2" y1="14" x2="6" y2="14" />
      <line x1="10" y1="8" x2="14" y2="8" />
      <line x1="18" y1="16" x2="22" y2="16" />
    </IconSvg>
  );
}

export function KeyIcon(props: IconProps) {
  return (
    <IconSvg {...props} strokeWidth={1.6}>
      <circle cx="8" cy="15" r="4" />
      <path d="M11 12l9-9" />
      <path d="M17 6l2.5 2.5" />
      <path d="M14.5 8.5l2 2" />
    </IconSvg>
  );
}

export function CodeIcon(props: IconProps) {
  return (
    <IconSvg {...props} strokeWidth={1.6}>
      <polyline points="16 18 22 12 16 6" />
      <polyline points="8 6 2 12 8 18" />
    </IconSvg>
  );
}

export function RotateCcwIcon(props: IconProps) {
  return (
    <IconSvg {...props} strokeWidth={1.6}>
      <path d="M3 12a9 9 0 1 0 3-6.7L3 8" />
      <path d="M3 3v5h5" />
    </IconSvg>
  );
}

export function FileTextIcon(props: IconProps) {
  return (
    <IconSvg {...props} strokeWidth={1.6}>
      <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
      <polyline points="14 2 14 8 20 8" />
      <line x1="8" y1="13" x2="16" y2="13" />
      <line x1="8" y1="17" x2="13" y2="17" />
    </IconSvg>
  );
}

export function XIcon(props: IconProps) {
  return (
    <IconSvg {...props} strokeWidth={1.75}>
      <line x1="18" y1="6" x2="6" y2="18" />
      <line x1="6" y1="6" x2="18" y2="18" />
    </IconSvg>
  );
}

export function PlugIcon(props: IconProps) {
  return (
    <IconSvg {...props} strokeWidth={1.6}>
      <path d="M12 22v-5" />
      <path d="M9 8V2" />
      <path d="M15 8V2" />
      <path d="M18 8v5a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V8Z" />
    </IconSvg>
  );
}

export function PanelCloseIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <rect x="3" y="4" width="18" height="16" rx="2.5" />
      <path d="M9 4v16M16.5 9.5 14 12l2.5 2.5" />
    </IconSvg>
  );
}

export function PanelOpenIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <rect x="3" y="4" width="18" height="16" rx="2.5" />
      <path d="M9 4v16M14 9.5l2.5 2.5-2.5 2.5" />
    </IconSvg>
  );
}

export function ResetViewIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M4 9.5A8.5 8.5 0 1 1 3.5 13" />
      <path d="M4 4.5v5h5" />
    </IconSvg>
  );
}

export function TrashIcon(props: IconProps) {
  return (
    <IconSvg {...props} strokeWidth={1.6}>
      <path d="M4.5 7h15M9.5 7V4.5h5V7M6.5 7l1 12.5h9l1-12.5M10.5 11v5M13.5 11v5" />
    </IconSvg>
  );
}

export function PencilIcon(props: IconProps) {
  return (
    <IconSvg {...props} strokeWidth={1.6}>
      <path d="M4 20l1-4.5L16.5 4a2.1 2.1 0 0 1 3 3L8 18.8 4 20z" />
      <path d="M14.5 6l3.5 3.5" />
    </IconSvg>
  );
}

export function CheckIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M5 12.5l4.5 4.5L19 7.5" />
    </IconSvg>
  );
}

export function GaugeIcon(props: IconProps) {
  return (
    <IconSvg {...props} strokeWidth={1.6}>
      <path d="M5 19.5a9 9 0 1 1 14 0" />
      <path d="M12 13.5l3.5-4.5" />
    </IconSvg>
  );
}

export function MoreIcon(props: IconProps) {
  return (
    <IconSvg {...props} strokeWidth={2.4}>
      <path d="M5.5 12h.01M12 12h.01M18.5 12h.01" />
    </IconSvg>
  );
}
