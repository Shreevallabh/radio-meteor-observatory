// Fast incandescent meteor entry with natural back-to-front decay.
// Tex.x runs along the flight path; Age and FlashFrac are normalized to Trail.Lifetime.
float flashFrac = max(FlashFrac, 0.08);
float travel = saturate(Age / flashFrac);
float head = lerp(0.05, 0.94, travel);
float behind = head - Tex.x;
float y = abs(Tex.y - 0.5);

// Atmospheric entry envelope: faint onset, peak ablation past mid-track, clean extinction.
float trackEnv = smoothstep(0.04, 0.30, Tex.x) * (1.0 - smoothstep(0.84, 0.96, Tex.x));
float headFade = smoothstep(0.0, 0.05, travel) * (1.0 - smoothstep(0.80, 1.0, travel));

// Time elapsed since the meteor head passed this point along the track.
float passAge = saturate((Tex.x - 0.05) / 0.89) * flashFrac;
float sincePass = Age - passAge;
float passed = smoothstep(-0.008, 0.012, sincePass);

// Crisp elongated meteoroid head.
float headWidth = 0.026 + 0.009 * Strength;
float headCore = 5.4 * exp(-(behind * behind * 520.0 + (y * y) / (headWidth * headWidth)));
float headHalo = 0.36 * exp(-(behind * behind * 85.0 + y * y * 145.0));

// Traveling tail decays from the entry end forward so no rigid line stays behind.
float tailDecay = lerp(0.11, 0.22, saturate((Strength - 0.75) / 1.25));
float tailFade = passed * exp(-max(0.0, sincePass) / tailDecay) * (1.0 - smoothstep(0.86, 1.0, Age));
float tailWidth = 0.016 + 0.006 * Strength + 0.025 * saturate(sincePass / 0.35);
float tailProfile = exp(-(y * y) / (tailWidth * tailWidth));
float tailCool = saturate(max(0.0, sincePass) / (tailDecay * 1.4));
float3 tailColor = lerp(float3(0.96, 0.97, 1.00), float3(0.58, 0.84, 0.95), tailCool);

// Subtle diffusing afterglow puff near peak ablation for stronger echoes only.
float strongMask = saturate((Strength - 0.95) / 0.9);
float peakZone = exp(-pow((Tex.x - 0.68) / 0.16, 2.0));
float wispBreakup = 0.65 + 0.35 * sin(Tex.x * 46.0 + sincePass * 6.0) * sin(Tex.x * 19.0 - 1.2);
float puffWidth = 0.028 + 0.055 * saturate(sincePass / 0.45);
float puffFade = passed * exp(-max(0.0, sincePass) / 0.42) * (1.0 - smoothstep(0.75, 1.0, Age));
float puff = 0.38 * strongMask * peakZone * wispBreakup * puffFade * exp(-(y * y) / (puffWidth * puffWidth));

float3 headCol = float3(1.00, 0.96, 0.90) * (headCore + headHalo) * headFade;
float3 tailCol = tailColor * (2.3 * tailFade * tailProfile);
float3 puffCol = float3(0.58, 0.84, 0.95) * puff;
return Strength * trackEnv * (headCol + tailCol + puffCol);
