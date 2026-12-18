// Fast incandescent meteor entry followed by a subtle fading ionized wake.
// Tex.x runs along the flight path; Age and FlashFrac are normalized to Trail.Lifetime.
float flashFrac = max(FlashFrac, 0.08);
float travel = saturate(Age / flashFrac);
float head = lerp(0.05, 0.94, travel);
float behind = head - Tex.x;
float y = abs(Tex.y - 0.5);

// Atmospheric entry: faint onset, peak ablation near mid-track, clean extinction.
float trackEnv = smoothstep(0.04, 0.28, Tex.x) * (1.0 - smoothstep(0.84, 0.96, Tex.x));
float headFade = smoothstep(0.0, 0.04, travel) * (1.0 - smoothstep(0.82, 1.0, travel));
float wakeFade = (1.0 - smoothstep(flashFrac * 0.75, 1.0, Age));

// Sharp elongated meteoroid head instead of an oversized bloom sphere.
float headWidth = 0.028 + 0.010 * Strength;
float headCore = 5.5 * exp(-(behind * behind * 520.0 + (y * y) / (headWidth * headWidth)));
float headHalo = 0.40 * exp(-(behind * behind * 80.0 + y * y * 140.0));

// Narrow trailing streak behind the moving head during transit.
float streakMask = smoothstep(-0.003, 0.006, behind) * exp(-5.0 * max(0.0, behind));
float streakWidth = 0.018 + 0.007 * Strength;
float fastStreak = 2.4 * streakMask * exp(-(y * y) / (streakWidth * streakWidth)) * headFade;

// Persistent ionized plasma wake left along the traversed path.
float wakeMask = smoothstep(0.0, 0.03, behind) * smoothstep(0.04, 0.14, Tex.x);
float wakeWidth = 0.024 + 0.016 * Age;
float ionWake = 0.75 * wakeMask * exp(-(y * y) / (wakeWidth * wakeWidth)) * wakeFade * smoothstep(0.04, flashFrac, Age);

float3 headCol = float3(1.00, 0.96, 0.90) * (headCore * headFade + fastStreak + headHalo * headFade);
float3 wakeCol = float3(0.54, 0.82, 0.95) * ionWake;
return Strength * trackEnv * (headCol + wakeCol);
