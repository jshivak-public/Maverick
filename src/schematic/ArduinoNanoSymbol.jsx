import { leftPins, rightPins } from "./pins";

export default function ArduinoNanoSymbol() {
  const bodyX = 72;
  const bodyY = 56;
  const bodyW = 216;
  const bodyH = 400;
  const pinStartY = bodyY + 32;
  const pinSpacing = 24;
  const leftPinX1 = bodyX - 24;
  const leftPinX2 = bodyX;
  const rightPinX1 = bodyX + bodyW;
  const rightPinX2 = bodyX + bodyW + 24;

  return (
    <svg className="nano-svg" viewBox="0 0 360 496">
      <text x="180" y="24" className="nano-ref" textAnchor="middle">U1</text>
      <text x="180" y="48" className="nano-name" textAnchor="middle">ARDUINO_NANO</text>

      <rect
        x={bodyX}
        y={bodyY}
        width={bodyW}
        height={bodyH}
        rx="24"
        ry="24"
        className="nano-body-svg"
      />

      <text
        x={bodyX + bodyW / 2}
        y={bodyY + bodyH / 2}
        className="nano-chip-label-svg"
        textAnchor="middle"
        dominantBaseline="middle"
        transform={`rotate(-90 ${bodyX + bodyW / 2} ${bodyY + bodyH / 2})`}
      >
        NANO
      </text>

      {leftPins.map(([number, label], index) => {
        const y = pinStartY + index * pinSpacing;

        return (
          <g key={number}>
            <text x={leftPinX1 - 8} y={y} className="nano-pin-number-svg" textAnchor="end" dominantBaseline="middle">
              {number}
            </text>
            <line x1={leftPinX1} y1={y} x2={leftPinX2} y2={y} className="nano-pin-line-svg" />
            <text x={bodyX + 16} y={y} className="nano-pin-label-svg" textAnchor="start" dominantBaseline="middle">
              {label}
            </text>
          </g>
        );
      })}

      {rightPins.map(([number, label], index) => {
        const y = pinStartY + index * pinSpacing;

        return (
          <g key={number}>
            <text x={bodyX + bodyW - 16} y={y} className="nano-pin-label-svg" textAnchor="end" dominantBaseline="middle">
              {label}
            </text>
            <line x1={rightPinX1} y1={y} x2={rightPinX2} y2={y} className="nano-pin-line-svg" />
            <text x={rightPinX2 + 8} y={y} className="nano-pin-number-svg" textAnchor="start" dominantBaseline="middle">
              {number}
            </text>
          </g>
        );
      })}
    </svg>
  );
}