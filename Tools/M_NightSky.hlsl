// A fixed sky for the exhibit. Stars and mountain silhouettes are illustrative.
float3 d = -normalize(ToEye);
float h = max(d.z, 0.0);
float az = atan2(d.y, d.x);
float glow = pow(saturate(0.55 + 0.45 * cos(az + 0.7)), 2.0);
float3 sky = lerp(float3(0.024, 0.061, 0.113), float3(0.0012, 0.003, 0.010), saturate(1.0 - exp(-4.4 * h)));
sky += float3(0.095, 0.046, 0.023) * glow * exp(-19.0 * h);

// Two irregular ridgelines provide depth and a stable horizon in the headset.
float farRidge = 0.016 + 0.016 * sin(7*az) + 0.011 * sin(14*az+2) + 0.008 * sin(29*az) + 0.005 * sin(54*az+1.4) + 0.002 * sin(137*az);
float nearRidge = -0.013 + 0.012 * sin(9*az+1) + 0.008 * sin(21*az) + 0.005 * sin(43*az+2) + 0.002 * sin(162*az);
float aa = max(fwidth(d.z), 0.00008);

// Hash cells in world direction so points stay fixed when the viewer moves.
float3 cell = d * 88.0;
float3 seed = frac(floor(cell) * float3(0.1031, 0.1030, 0.0973));
seed += dot(seed, seed.yzx + 33.33);
float3 rnd = frac((seed.xxy + seed.yxx) * seed.zyx);
float brightness = pow(rnd.z, 12.0);
float radius = max(0.042, length(fwidth(cell)) * 0.28);
float delta = length(frac(cell) - (0.23 + 0.54 * rnd));
float star = exp(-delta * delta / (radius * radius)) * (0.09 + 3.3 * brightness);
sky += star * smoothstep(0.02, 0.23, h) * lerp(float3(0.76,0.86,1), float3(1,0.91,0.75), rnd.y);

float3 back = float3(0.008,0.017,0.033) + glow * float3(0.006,0.004,0.003);
sky = lerp(back, sky, smoothstep(farRidge-aa, farRidge+aa, d.z));
float3 ground = lerp(float3(0.0015,0.003,0.006), float3(0.003,0.007,0.013), exp(min(0.0,d.z)*7));
return lerp(ground, sky, smoothstep(nearRidge-aa, nearRidge+aa, d.z));
