import { GRID_SIZE } from "./constants";
import { getIcGeometry } from "./geometry";

export default function SchematicPart({ part }) {
  if (part.type === "resistor") {
    return (
      <svg width="64" height="32" viewBox="-32 -16 64 32" className="schematic-part-svg">
        <rect x="-22" y="-22" width="44" height="44" fill="white" opacity="0.96" pointerEvents="none" />
        <line x1="-32" y1="0" x2="-24" y2="0" className="nano-pin-line-svg" />
        <polyline
          points="-24,0 -20,-8 -16,8 -12,-8 -8,8 -4,-8 0,8 4,-8 8,8 12,-8 16,8 20,-8 24,0"
          fill="none"
          className="nano-pin-line-svg"
        />
        <line x1="24" y1="0" x2="32" y2="0" className="nano-pin-line-svg" />
        <circle cx="-32" cy="0" r="4" fill="#b91c1c" />
        <circle cx="32" cy="0" r="4" fill="#b91c1c" />
        <text x="0" y="-12" textAnchor="middle" className="schematic-part-label">
          {part.label || "R"}
        </text>
      </svg>
    );
  }

  if (part.type === "capacitor") {
    return (
      <svg width="64" height="32" viewBox="-32 -16 64 32" className="schematic-part-svg">
        <rect x="-14" y="-22" width="28" height="44" fill="white" opacity="0.96" pointerEvents="none" />
        <line x1="-32" y1="0" x2="-8" y2="0" className="nano-pin-line-svg" />
        <line x1="-8" y1="-12" x2="-8" y2="12" className="nano-pin-line-svg" />
        <line x1="8" y1="-12" x2="8" y2="12" className="nano-pin-line-svg" />
        <line x1="8" y1="0" x2="32" y2="0" className="nano-pin-line-svg" />
        <circle cx="-32" cy="0" r="4" fill="#b91c1c" />
        <circle cx="32" cy="0" r="4" fill="#b91c1c" />
        <text x="0" y="-14" textAnchor="middle" className="schematic-part-label">
          {part.label || "C"}
        </text>
      </svg>
    );
  }

  if (part.type === "inductor") {
    return (
      <svg width="80" height="44" viewBox="-40 -22 80 44" className="schematic-part-svg">
        <rect x="-34" y="-20" width="68" height="40" fill="white" opacity="0.96" pointerEvents="none" />
        <line x1="-40" y1="0" x2="-26" y2="0" className="nano-pin-line-svg" />
        <path
          d="M-26 0 C-26 -14 -14 -14 -14 0 C-14 -14 -2 -14 -2 0 C-2 -14 10 -14 10 0 C10 -14 22 -14 22 0"
          fill="none"
          className="nano-pin-line-svg"
        />
        <line x1="22" y1="0" x2="40" y2="0" className="nano-pin-line-svg" />
        <circle cx="-40" cy="0" r="4" fill="#b91c1c" />
        <circle cx="40" cy="0" r="4" fill="#b91c1c" />
        <text x="0" y="-15" textAnchor="middle" className="schematic-part-label">
          {part.label || "L"}
        </text>
      </svg>
    );
  }

  if (part.type === "potentiometer") {
    return (
      <svg width="96" height="70" viewBox="-48 -54 96 70" className="schematic-part-svg">
        <rect x="-44" y="-50" width="88" height="64" fill="white" opacity="0.96" pointerEvents="none" />
        <line x1="-40" y1="0" x2="-26" y2="0" className="nano-pin-line-svg" />
        <polyline
          points="-26,0 -21,-8 -16,8 -11,-8 -6,8 -1,-8 4,8 9,-8 14,8 19,-8 24,0"
          fill="none"
          className="nano-pin-line-svg"
        />
        <line x1="24" y1="0" x2="40" y2="0" className="nano-pin-line-svg" />
        <line x1="0" y1="-40" x2="0" y2="-12" className="nano-pin-line-svg" />
        <path d="M-7 -28 L0 -40 L7 -28" fill="none" className="nano-pin-line-svg" />
        <circle cx="-40" cy="0" r="4" fill="#b91c1c" />
        <circle cx="40" cy="0" r="4" fill="#b91c1c" />
        <circle cx="0" cy="-40" r="4" fill="#b91c1c" />
        <text x="0" y="-46" textAnchor="middle" className="schematic-part-label">
          {part.label || "POT"}
        </text>
      </svg>
    );
  }

  if (part.type === "led") {
    return (
      <svg width="80" height="44" viewBox="-40 -22 80 44" className="schematic-part-svg">
        <rect x="-42" y="-24" width="84" height="48" fill="white" opacity="0.96" pointerEvents="none" />
        <line x1="-40" y1="0" x2="-14" y2="0" className="nano-pin-line-svg" />
        <polygon points="-14,-13 -14,13 10,0" fill="none" className="nano-pin-line-svg" />
        <line x1="14" y1="-14" x2="14" y2="14" className="nano-pin-line-svg" />
        <line x1="14" y1="0" x2="40" y2="0" className="nano-pin-line-svg" />
        <path d="M20 -14 L32 -26" className="nano-pin-line-svg" />
        <path d="M25 -8 L37 -20" className="nano-pin-line-svg" />
        <circle cx="-40" cy="0" r="4" fill="#b91c1c" />
        <circle cx="40" cy="0" r="4" fill="#b91c1c" />
        <text x="0" y="-15" textAnchor="middle" className="schematic-part-label">
          LED
        </text>
      </svg>
    );
  }

  if (part.type === "pushbutton" || part.type === "switch") {
    return (
      <svg width="80" height="44" viewBox="-40 -22 80 44" className="schematic-part-svg">
        <rect x="-42" y="-24" width="84" height="48" fill="white" opacity="0.96" pointerEvents="none" />
        <line x1="-40" y1="0" x2="-12" y2="0" className="nano-pin-line-svg" />
        <line x1="12" y1="0" x2="40" y2="0" className="nano-pin-line-svg" />
        <circle cx="-12" cy="0" r="4" fill="#b91c1c" />
        <circle cx="12" cy="0" r="4" fill="#b91c1c" />
        <line x1="-5" y1="-4" x2="10" y2="-14" className="nano-pin-line-svg" />
        <text x="0" y="-16" textAnchor="middle" className="schematic-part-label">
          {part.type === "pushbutton" ? "BTN" : "SW"}
        </text>
      </svg>
    );
  }

  if (part.type === "connector" || part.type === "blank_connector") {
    const pinCount = part.pinCount || 4;
    const spacing = 24;
    const bodyH = pinCount * spacing + 18;
    const firstY = 16;

    return (
      <svg width="88" height={bodyH + 32} viewBox={`-32 -16 88 ${bodyH + 32}`} className="schematic-part-svg">
        <rect x="-30" y="-14" width="86" height={bodyH + 28} fill="white" opacity="0.96" pointerEvents="none" />
        <text x="20" y="0" textAnchor="middle" className="schematic-part-label">
          {part.label || "J?"}
        </text>
        <rect x="0" y="10" width="44" height={bodyH} className="blank-part-body" />
        {Array.from({ length: pinCount }).map((_, index) => {
          const y = firstY + index * spacing;
          return (
            <g key={index}>
              <line x1="-24" y1={y} x2="0" y2={y} className="nano-pin-line-svg" />
              <circle cx="-24" cy={y} r="4" fill="#b91c1c" />
              <text x="8" y={y + 4} className="blank-part-pin-label">
                {index + 1}
              </text>
            </g>
          );
        })}
      </svg>
    );
  }

  if (part.type === "blank_ic" || part.type === "datasheet_ic") {
    const {
      pins,
      leftCount,
      spacing,
      bodyW,
      bodyX,
      bodyY,
      bodyH,
      leftPinOuterX,
      leftPinInnerX,
      rightPinInnerX,
      rightPinOuterX,
      firstPinY,
      labelX,
      refY,
      nameY,
      minX,
      minY,
      viewW,
      viewH,
    } = getIcGeometry(part);

    return (
      <svg
        width={viewW}
        height={viewH}
        viewBox={`${minX} ${minY} ${viewW} ${viewH}`}
        className="schematic-part-svg"
      >
        <text x={labelX} y={refY} textAnchor="middle" className="schematic-part-label">
          {part.ref || part.label || "U?"}
        </text>

        <text x={labelX} y={nameY} textAnchor="middle" className="schematic-part-label">
          {part.name || part.label || "BLANK IC"}
        </text>

        <rect
          x={bodyX}
          y={bodyY}
          width={bodyW}
          height={bodyH}
          className={part.type === "datasheet_ic" ? "datasheet-ic-body" : "blank-ic-body"}
        />

        <circle cx={bodyX + GRID_SIZE} cy={bodyY + GRID_SIZE} r="5" fill="#991b1b" />

        {pins.map((pin, index) => {
          const isLeft = index < leftCount;
          const rowIndex = isLeft ? index : index - leftCount;
          const y = firstPinY + rowIndex * spacing;
          const pinLabel = pin.label || pin.name || `P${index + 1}`;
          const pinLabelStyle = {
            fontSize: pinLabel.length >= 24 ? "9px" : pinLabel.length >= 16 ? "10px" : "11px",
          };

          return (
            <g key={`${pin.number || index}-${pinLabel}`}>
              {isLeft ? (
                <>
                  <line
                    x1={leftPinOuterX}
                    y1={y}
                    x2={leftPinInnerX}
                    y2={y}
                    className="nano-pin-line-svg"
                  />
                  <circle cx={leftPinOuterX} cy={y} r="4" fill="#b91c1c" />
                  <text
                    x={bodyX + GRID_SIZE}
                    y={y}
                    dominantBaseline="middle"
                    className="blank-part-pin-label"
                    style={pinLabelStyle}
                  >
                    {pinLabel}
                  </text>
                </>
              ) : (
                <>
                  <line
                    x1={rightPinInnerX}
                    y1={y}
                    x2={rightPinOuterX}
                    y2={y}
                    className="nano-pin-line-svg"
                  />
                  <circle cx={rightPinOuterX} cy={y} r="4" fill="#b91c1c" />
                  <text
                    x={rightPinInnerX - GRID_SIZE}
                    y={y}
                    textAnchor="end"
                    dominantBaseline="middle"
                    className="blank-part-pin-label"
                    style={pinLabelStyle}
                  >
                    {pinLabel}
                  </text>
                </>
              )}
            </g>
          );
        })}
      </svg>
    );
  }

  if (part.type === "datasheet_placeholder") {
    return (
      <svg width="180" height="76" viewBox="-12 -28 180 76" className="schematic-part-svg">
        <rect x="-10" y="-26" width="176" height="74" fill="white" opacity="0.96" pointerEvents="none" />
        <text x="78" y="-12" textAnchor="middle" className="schematic-part-label">
          {part.ref || "U?"}
        </text>
        <text x="78" y="4" textAnchor="middle" className="schematic-part-label">
          Upload Datasheet
        </text>
        <rect x="0" y="10" width="156" height="46" className="blank-part-body" />
        <circle cx="14" cy="24" r="5" fill="#991b1b" />
      </svg>
    );
  }


  if (part.type === "net_label") {
    const label = String(part.label || "NET");
    const width = Math.max(88, Math.min(220, 42 + label.length * 8));
    return (
      <svg width={width} height="40" viewBox={`0 -20 ${width} 40`} className="schematic-part-svg schematic-net-label-svg">
        <circle cx={width / 2} cy="0" r="6" className="schematic-net-symbol-junction" />
        <circle cx={width / 2} cy="0" r="3" fill="#b91c1c" />
        <line x1={width / 2} y1="0" x2={width / 2 + 14} y2="0" className="nano-pin-line-svg" />
        <path d={`M${width / 2 + 14} -12 H${width - 8} L${width} 0 L${width - 8} 12 H${width / 2 + 14} Z`} className="schematic-net-label-flag" />
        <text x={width / 2 + 24} y="4" className="schematic-net-label-text">{label}</text>
      </svg>
    );
  }

  if (part.type === "gnd") {
    return (
      <svg width="40" height="56" viewBox="-20 0 40 56" className="schematic-part-svg schematic-net-symbol-svg">
        <line x1="0" y1="0" x2="0" y2="16" className="nano-pin-line-svg" />
        <circle cx="0" cy="0" r="6" className="schematic-net-symbol-junction" />
        <circle cx="0" cy="0" r="3" fill="#b91c1c" />
        <line x1="-16" y1="16" x2="16" y2="16" className="nano-pin-line-svg" />
        <line x1="-8" y1="24" x2="8" y2="24" className="nano-pin-line-svg" />
        <line x1="-4" y1="32" x2="4" y2="32" className="nano-pin-line-svg" />
        <text x="0" y="48" textAnchor="middle" className="schematic-part-label">
          {part.label || "GND"}
        </text>
      </svg>
    );
  }

  if (part.type === "vcc") {
    return (
      <svg width="48" height="48" viewBox="-24 -52 48 60" className="schematic-part-svg schematic-net-symbol-svg">
        <line x1="0" y1="0" x2="0" y2="-24" className="nano-pin-line-svg" />
        <circle cx="0" cy="0" r="6" className="schematic-net-symbol-junction" />
        <circle cx="0" cy="0" r="3" fill="#b91c1c" />
        <polygon points="0,-40 -12,-24 12,-24" fill="#991b1b" />
        <text x="0" y="-43" textAnchor="middle" className="schematic-part-label">
          {part.label || "3V3"}
        </text>
      </svg>
    );
  }

  return null;
}