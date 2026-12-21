"""Unified 6-preset GPU GLSL shader renderer for Deskbar static 4K and live wallpapers.

Uses OpenGL 3.3 Core Profile via PySide6.QtOpenGL with zero extra dependencies.
Works identically on Windows 11 and macOS Core Profile.
"""
from __future__ import annotations

import logging
import os
from typing import Tuple

from .rgb_engine import ECLIPSE_ROTATIONS_PER_SECOND, wallpaper_hue

log = logging.getLogger(__name__)

# (canonical_slug, display_label, rgb_effect_name)
WALLPAPER_PRESETS: tuple[tuple[str, str, str], ...] = (
    ("spectrum", "Spectrum", "spectrum_cycle"),
    ("aurora", "Aurora", "spectrum_aurora"),
    ("eclipse", "Eclipse", "spectrum_eclipse"),
    ("orbit", "Orbit", "spectrum_ripple"),
    ("prism", "Prism", "spectrum_prism"),
    ("starlight", "Starlight", "spectrum_starlight"),
)

WALLPAPER_PRESET_INDEX: dict[str, int] = {
    slug: idx for idx, (slug, _, _) in enumerate(WALLPAPER_PRESETS)
}

WALLPAPER_PRESET_LABELS: dict[str, str] = {
    slug: title for slug, title, _ in WALLPAPER_PRESETS
}

WALLPAPER_STYLE_ALIASES: dict[str, str] = {
    "aurora_mesh": "aurora",
    "solar_horizon": "spectrum",
    "wave": "eclipse",
    "cyber_grid": "eclipse",
    "ripple": "orbit",
    "prism_rings": "orbit",
}

EFFECT_TO_WALLPAPER: dict[str, str] = {
    eff: slug for slug, _, eff in WALLPAPER_PRESETS
}
EFFECT_TO_WALLPAPER["spectrum_orbit"] = "orbit"
EFFECT_TO_WALLPAPER["spectrum_wave"] = "eclipse"

# Projected radii (in screen heights), rotation, star phase, hue offset.
# Both renderers use this arrangement for the opening frame.
ORBIT_RINGS = (
    (0.574, 0.136,  0.443,  2.715, 0.500),
    (0.552, 0.116,  0.296, -1.241, 0.720),
    (0.511, 0.119,  0.198,  2.646, 0.770),
    (0.459, 0.132,  0.160,  0.849, 0.870),
    (0.422, 0.149, -0.014, -1.151, 0.040),
    (0.403, 0.190, -0.030,  1.097, 0.145),
    (0.411, 0.217, -0.287, -2.596, 0.125),
    (0.426, 0.248, -0.590,  0.119, 0.407),
    (0.458, 0.277, -0.750,  2.663, 0.319),
)

STATIC_SIGNATURE_TIMES: dict[str, float] = {
    "spectrum": 52.0,
    "aurora": 10.8,
    "eclipse": 18.6,
    "orbit": 0.0,
    "prism": 11.0,
    "starlight": 29.0,
}


def normalize_wallpaper_style(style: str) -> str:
    """Resolve canonical wallpaper slugs and legacy aliases; raise ValueError if unknown."""
    key = str(style or "").strip().lower()
    if key in WALLPAPER_STYLE_ALIASES:
        return WALLPAPER_STYLE_ALIASES[key]
    if key in WALLPAPER_PRESET_INDEX:
        return key
    raise ValueError(f"Unknown wallpaper style: {style!r}")


def effect_to_wallpaper_preset(effect: str, fallback: str = "aurora") -> str:
    """Map an RGB engine effect name to its matching wallpaper preset slug."""
    eff = str(effect or "").strip().lower()
    if eff in EFFECT_TO_WALLPAPER:
        return EFFECT_TO_WALLPAPER[eff]
    try:
        return normalize_wallpaper_style(fallback)
    except ValueError:
        return "aurora"


VERTEX_SHADER_330 = """
#version 330 core
const vec2 kQuad[3] = vec2[3](
    vec2(-1.0, -1.0),
    vec2( 3.0, -1.0),
    vec2(-1.0,  3.0)
);
out vec2 vUv;
uniform float uVerticalScale;
void main() {
    vec2 p = kQuad[gl_VertexID];
    // Window surfaces are bottom-up, QImage readback is top-down.
    vUv = p * vec2(0.5, uVerticalScale) + 0.5;
    gl_Position = vec4(p, 0.0, 1.0);
}
"""


FRAGMENT_SHADER_330 = """
#version 330 core
in vec2 vUv;
out vec4 fragColor;

uniform vec2 uResolution;
uniform float uTime;
uniform int uPresetA;
uniform int uPresetB;
uniform float uMix;
uniform float uLight;
uniform vec3 uTint;
uniform float uTintMix;

uniform vec2 uHues;
uniform float uEclipsePhase;

const float TAU = 6.28318530718;
float sat(float x) { return clamp(x, 0.0, 1.0); }
float sq(float x) { return x*x; }
float bell(float x) { return exp(-x*x); }
mat2 rotate(float a) {
    float c = cos(a), s = sin(a);
    return mat2(c,s,-s,c);
}

// Distances are in units of screen height. Integrate thin strokes over a
// pixel so subpixel details fade smoothly as the scene moves or scales.
float inside(float d) {
    float aa = max(fwidth(d)*0.6, 0.000001);
    return 1.0 - smoothstep(-aa, aa, d);
}
float line(float d, float width) {
    float sigma = length(vec2(width, 0.53*fwidth(d)));
    return bell(d/sigma)*width/sigma;
}
float hash12(vec2 p) {
    vec3 v = fract(p.xyx * vec3(0.1031, 0.1030, 0.0973));
    v += dot(v, v.yzx + 33.33);
    return fract((v.x + v.y) * v.z);
}

// The anchor follows the peripheral effect. Nearby hues spread around
// it on the circle, remaining continuous where magenta passes into red.
vec3 pigment(float hue) {
    vec3 f = abs(fract(hue+vec3(0,2,1)/3.0)*6.0-3.0);
    vec3 rgb = smoothstep(vec3(0.02),vec3(1.98),f-0.53);
    return rgb*0.965 + vec3(0.035,0.049,0.084);
}
vec3 ground(vec2 p, vec3 hue) {
    float glow = bell(length(p)*1.95);
    return mix(vec3(0.012,0.019,0.049)+hue*glow*0.071,
               vec3(0.95,0.965,0.998)-(1.0-hue)*glow*0.13,uLight);
}
vec3 lightInk(vec3 hue) {
    return mix(hue, -(1.0-hue)*0.85, uLight);
}

// Spectrum | Overlapping satin folds extend across the whole display.
// Each fold casts a narrow shadow and picks up its neighbor's color.
vec3 spectrum(vec2 p, float t, float h) {
    float s = t*0.046;
    vec2 q = rotate(-0.78+0.128*sin(s))*p;
    float x = q.x+0.095*cos(0.83*s);
    float y = q.y + 0.163*sin(3.72*x + 0.74*sin(s)) - 0.04;
    float base = h+0.255*x-0.271*q.y;
    vec3 col = ground(p,pigment(base))+0.18*lightInk(pigment(base));
    for(int i=0; i<6; ++i) {
        float k = 2.5-float(i);
        float bend = 0.085*sin(4.18*x+k*0.82+s*0.86);
        float d = y+0.228*k + bend + 0.122*cos(3.5*x+1.3*k-0.64*s);
        float v = max(d,0.0);
        float hue = base+0.033*k+0.058*sin(x*3.3+0.94*k+s*0.38);
        vec3 silk = pigment(hue-0.24*v);
        vec3 rim = pigment(hue+0.129+0.059*cos(3.6*x-s));
        float key = 0.48+0.52*cos(3.43*x-1.75*k+s*1.12);
        float reflection = bell((v-0.094-0.07*sin(2.8*x+s+k))*8.4);
        float sheen = exp(-v*7.7);
        float energy = (0.17+0.57*key)*sheen + (0.053+0.32*key)*reflection;
        float foil = bell(v*56.0)*(0.22+0.34*key)+0.14*bell((v-0.012)*98.0);
        vec3 face = mix(vec3(0.01,0.014,0.048),vec3(0.94,0.95,0.99),uLight)
                  + lightInk(silk)*(0.035+energy*0.85) + lightInk(rim)*foil;
        face += 0.083*reflection*key + 0.16*foil;
        float twin = d - 0.026 - 0.021*sin(3.4*x+k+s*0.68);
        float detail = d*314.0 + 1.4*cos(k+0.3*x);
        float satin = sq(sin(detail))*(1.0-smoothstep(0.55,1.65,fwidth(detail)));
        face += lightInk(rim)*0.125*bell(twin*18.0)*satin*key;
        face += mix(rim,vec3(1.0),0.52)*0.36*key*line(twin,0.00122);
        float edge = line(d,0.0012);
        col *= 1.0-0.35*bell(d*20.0)*(1.0-uLight);
        col = mix(col,face,inside(-d));
        col += mix(rim,vec3(1),0.57)*edge*(0.1+0.47*key);
    }
    return col;
}

// Aurora | Three translucent folds of light with silk-fine striations.
vec3 aurora(vec2 p, float t, float h) {
    vec3 col = ground(p,pigment(h));
    for (int i=0; i<3; ++i) {
        float k = float(i);
        float s = 0.064*t+1.77*k;
        float x = p.x - 0.28*p.y + 0.13*sin(p.y*4.0+0.62*sin(s)+k)
                + 0.049*sin(p.x*7.0+s)*p.y;
        float bend = sin(x*4.4+0.42*sin(s)+k*0.73);
        float y = p.y - 0.22*x - 0.137*bend + 0.119 - k*0.12
                - 0.076*cos(x*8.2-s*0.56);
        float rays = 0.63 + 0.21*cos(x*13.0+s)+0.10*sin(x*34.0-s)
                   + 0.04*sin(x*99.0+s)+0.045*cos(x*309.0-s*2.0) + 0.025*cos(x*629.0+s);
        float fold = bell((x-0.05+0.27*cos(s*0.68))*2.22);
        float edge = smoothstep(-0.024,0.013,y)*exp(-max(y,0.0)*6.0);
        float fabric = (0.61*edge + 0.35*bell(y*7.0)+0.22*bell(y*45.0))*rays;
        float intensity = fabric*fold*(1.35-k*0.24);
        vec3 hue = pigment(h+0.12*k-0.09+0.27*x+0.32*y+0.053*bend);
        col += lightInk(hue)*intensity*(1.0-0.53*mix(col,1.0-col,uLight));
        col += mix(hue,vec3(1),0.45)*(line(y,0.0011)+0.27*bell(y*114.0))*fold*rays*0.70;
        float strand = line(y-0.024+0.013*sin(7.0*x+s),0.00061);
        col += lightInk(hue)*strand*fold*0.49;
    }
    return col;
}

// Eclipse | The bright limb follows the same clock as the LED crescent.
vec3 eclipse(vec2 p, float t, float h) {
    vec2 q = p - vec2(0.045,0.0);
    vec2 axis = vec2(cos(TAU*uEclipsePhase),sin(TAU*uEclipsePhase));
    float r = length(q);
    vec2 n = q/max(r,0.0001);
    float along = dot(n,axis);
    float across = dot(n,vec2(-axis.y,axis.x));
    float d = r-0.304;
    float arc = pow(sat(0.5+0.5*along),4.0);
    float back = pow(sat(0.5-0.5*along),7.0);
    vec3 core = pigment(h+0.095*across);
    vec3 fringe = pigment(h-0.18+0.12*across+0.42*d);
    vec3 remote = pigment(h+0.225+0.088*across);
    vec3 bg = ground(q,fringe);
    float blaze = exp(-max(0.0,d)*7.8);
    float beam = 0.65+0.24*cos(14.0*across+0.07*t)+0.11*cos(22.0*across-0.13*t);
    float face = inside(-d);
    vec3 light = (fringe*(0.11+0.61*beam*arc)+remote*back*0.38)*blaze;
    light += core*(0.64*exp(-max(d,0.0)*28.0)+0.37*bell(d*11.0))*arc;
    light += remote*back*bell(d*57.0)*0.55;
    light += mix(core,remote,back)*bell(d*119.0)*(0.075+arc*0.68);
    vec3 body = mix(vec3(0.008,0.012,0.032),vec3(0.971,0.981,0.997),uLight);
    body += lightInk(fringe)*bell(d*14.0)*0.092*(0.12+arc);
    vec3 day = (0.86*light-vec3(max(light.r,max(light.g,light.b))));
    vec3 col = mix(body,bg+mix(light,day/(1.0-0.58*day),uLight),face);
    vec3 rim = mix(core,remote,back);
    float caustic = d-0.017*(1.0+along)-0.006*across;
    col += lightInk(rim)*line(caustic,0.00088)*0.64*sq(1.0-abs(along));
    col += mix(rim,vec3(1.0),0.66)*line(d,0.00135)*(0.25+arc+0.54*back);
    col += mix(rim,vec3(1.0),0.65)*bell(d*310.0)*arc;
    vec2 source = q-0.304*axis;
    float dist = length(source);
    float glint = 0.84*bell(dist*38.0)+0.27*bell(dist*10.3);
    glint += (0.53*line(source.y,0.00085)+0.13*bell(source.y*226.0))*bell(source.x*3.1);
    col += mix(core,vec3(1),0.66)*glint*(1.0-0.61*uLight);
    return col;
}

// Orbit | Orthographic projections of circular paths. Tilt and rotate
// each plane, then use that same projection for its moving star.
const vec4 rings[9] = vec4[9](ORBIT_GEOMETRY);
const float accents[9] = float[9](ORBIT_HUES);
vec3 orbit(vec2 p, float t, float h) {
    vec2 q = p - vec2(0.035,0.0);
    vec3 col = ground(p,pigment(h+0.56));
    vec3 ink = vec3(0.0);
    float white = 0.0;
    for(int i=0; i<9; ++i) {
        float k = float(i);
        vec4 ring = rings[i];
        float spin = ring.z + 0.21*sin(0.066*t)
                   + 0.077*(sin(0.105*t+0.61*k)-sin(0.61*k));
        float tilt = asin(ring.y/ring.x) + 0.101*sin(0.093*t)*cos(0.59*k)
                   + 0.047*sin(0.115*t)*sin(1.5*k);
        vec2 u = rotate(-spin)*q;
        vec2 axes = ring.x*vec2(1.0, sin(tilt));
        vec2 v = u/axes;
        float radius = length(v);
        float d = (radius-1.0)*max(radius,0.01)/max(length(v/axes),0.03);

        float angle = ring.w + t*(0.091 + 0.0052*k);
        vec2 emitter = vec2(cos(angle),sin(angle));
        float dist = length(u-axes*emitter);
        float nearSide = 0.5+0.5*emitter.y*cos(tilt);
        float wake = pow(sat(dot(v,emitter)*0.5+0.5),6.0);
        float power = 0.22+0.74*wake+0.09*cos(0.83*k+0.1*t);
        vec3 hue = pigment(h+accents[i]+0.081*(v.x-cos(ring.w)));
        float wire = line(d,0.00112);
        float soft = bell(d*94.0);
        float size = (0.0054+0.0021*cos(1.54*k))*(0.80+0.46*nearSide);
        float spot = inside(dist-size);
        float halo = 0.63*bell(dist/(2.28*size))+0.26*bell(dist/(5.8*size));
        ink += hue*(power*(wire+0.18*soft)+halo+spot);
        white += spot*0.98+0.14*wire*wake;
    }
    col += mix(ink, -0.77*(vec3(max(ink.x,max(ink.y,ink.z)))-ink),uLight);
    col += white*(1.0-0.74*uLight);
    return col;
}

// Prism | Two triangular pieces of optical glass. Project the front
// and rear faces separately, retaining the light visible behind them.
vec2 prismDepth(float s) {
    return vec2(0.121+0.028*sin(s*0.9),-0.079+0.022*cos(s*0.73));
}

vec3 prismGlass(vec3 col, vec2 q, float s, float h) {
    vec2 depth = prismDepth(s);
    // Clip an orthographic ray against the three side planes of the glass.
    vec3 e = vec3(0.866*q.x+0.5*(0.378-q.y), -0.866*q.x+0.5*(0.378-q.y), q.y+0.276);
    vec3 d = vec3(0.866*depth.x-0.5*depth.y,-0.866*depth.x-0.5*depth.y,depth.y);
    vec3 g = e-d;
    vec3 seam = cross(e,d)/vec3(length(d.yz),length(d.xz),length(d.xy));
    float hull = min(min(e.x,min(g.y,g.z)),min(seam.y,-seam.z));
    float front = min(e.x,min(e.y,e.z));
    float back = min(g.x,min(g.y,g.z));
    float glass = inside(-hull);
    float side = inside(-seam.x);
    float depthPath = sat(min(1.0,e.x/d.x)-max(0.0,max(e.y/d.y,e.z/d.z)));
    float rear = inside(-back);
    float face = inside(-front);

    vec3 hue = pigment(h+q.y*0.52-0.10);
    vec3 cold = pigment(h-0.15+0.54*q.x);
    vec3 warm = pigment(h+0.19+0.24*q.y);

    col += lightInk(hue)*bell(hull*11.0)*0.063;
    vec3 base = mix(vec3(0.018,0.033,0.063),vec3(0.91,0.95,0.99),uLight);
    float caustic = bell((g.x+0.048)*24.0);
    float ribbon = q.y+0.43*q.x+0.09*sin(s);
    float gleam = 0.019+0.114*caustic+0.17*bell((e.z-0.058)*14.0);
    gleam += 0.16*bell((ribbon-0.23)*9.0)*inside(0.227-ribbon);
    gleam += 0.09*bell(front*24.0)+0.082*bell(back*26.0);
    vec3 pane = base+lightInk(cold)*gleam+lightInk(warm)*0.062*depthPath;
    pane += lightInk(hue)*(0.19*bell(seam.z*17.0)+0.08*rear);
    float v = mix(e.z/d.z, e.y/d.y, side);
    float streak = 0.25*bell((v-0.83)*7.0)+0.11*bell((v-0.3)*3.0);
    float strip = 0.23*bell((v-0.31)*21.0)+0.19*bell((v-0.28)*65.0);
    vec3 cut = base + lightInk(hue)*(streak+0.04) + lightInk(warm)*(strip+0.5*bell(v*9.0));
    cut += lightInk(cold)*bell((seam.x-0.028)*8.0)*0.6;
    cut += (0.5*line(v-0.935,0.007)+0.3*line(v-0.048,0.006))*(1.0-1.3*uLight);

    cut += lightInk(pigment(h+v*0.65))*bell((v-0.674)*11.0)*0.26;
    cut += (0.31*line(v-0.695,0.005)+0.25*line(v-0.776,0.011));
    cut += 0.62*bell((v-0.14)*13.0)*bell((q.y+0.084)*8.0);
    pane += 0.45*bell((ribbon-0.232)*87.0)*bell((q.y-0.315)*23.0);
    pane += lightInk(pigment(h-0.37+q.y*2.5))*0.18*bell((e.z-0.026)*58.0)*bell(q.x*6.0);
    pane += lightInk(warm)*0.22*bell((g.x-0.014)*53.0)*bell((q.y+0.16)*12.0);
    col = mix(col, mix(cut,pane,face)+0.56*(col-mix(vec3(0.0),vec3(1.0),uLight)),glass);


    // Polished edges with fine secondary reflections.
    float edge = line(front,0.0010)+line(hull,0.0010)+0.53*line(back,0.0009);
    edge += line(seam.x,0.00099)*glass*(1.0-face);
    float trim = (line(front-0.005,0.0009)+line(hull-0.0042,0.0008))*0.52;
    float focus = 0.125+0.47*bell((q.y-0.26)*8.0)+0.62*bell((q.x+0.17)*7.0);
    col += (edge+trim)*focus*mix(mix(hue,vec3(1.0),0.76),hue*0.48-0.55,uLight);
    col += uLight*(0.69*line(front-0.0023,0.0010)+0.32*line(back+0.0019,0.0010)+0.47*line(hull-0.0024,0.0011));
    return col;
}


// Intersect the beam with both side planes inside the glass.
vec2 prismHit(vec2 center, mat2 frame, float s, float y, float side) {
    float x = side*(0.378-y)*0.57735;
    return center + frame*(vec2(x,y)+0.26*prismDepth(s));
}

// Measure each color's crossing along the sloped glass face. Limit
// extrapolation well outside the illuminated part of the triangle.
float beamDistance(vec2 q, vec2 center, mat2 frame, float side) {
    vec2 tangent = frame*vec2(-side*0.57735,1.0);
    return (q.x-center.x)-clamp(q.y-center.y,-0.105,0.105)*tangent.x/tangent.y;
}

vec3 prism(vec2 p, float t, float h) {
    float s = t*0.053;
    vec2 q = rotate(-0.235 + 0.081*sin(s)) * p;
    vec3 col = ground(p,pigment(h));
    vec2 a = vec2(-0.333,0.036+0.029*sin(s));
    vec2 b = vec2(0.346,-0.039+0.041*cos(s));
    mat2 left = rotate(-0.16+0.13*cos(s));
    mat2 right = rotate(-0.024+0.12*sin(0.82*s));
    col = prismGlass(col,transpose(left)*(q-a)/0.90,s,h-0.09);
    col = prismGlass(col,transpose(right)*(q-b)/-0.79,s+1.7,h+0.024);

    float y = 0.101 + 0.046*sin(1.12*s);
    float z = 0.060 + 0.039*cos(1.23*s);
    vec2 A = prismHit(a,0.90*left,s,y,-1.0);
    vec2 B = prismHit(a,0.90*left,s,y,1.0);
    vec2 C = prismHit(b,-0.79*right,s+1.7,z,1.0);
    vec2 D = prismHit(b,-0.79*right,s+1.7,z,-1.0);
    float x = q.x;
    float entry = beamDistance(q,A,left,-1.0);
    float first = beamDistance(q,B,left,1.0);
    float second = beamDistance(q,C,right,1.0);
    float exitRay = beamDistance(q,D,right,-1.0);
    float ab = sat(entry/max(entry-first,0.01));
    float bc = sat(first/max(first-second,0.01));
    float cd = sat(second/max(second-exitRay,0.01));
    float rayY = A.y + (B.y-A.y)*ab + (C.y-B.y)*bc + (D.y-C.y)*cd;
    float dy = q.y-rayY-0.29*min(entry,0.0)-0.178*max(exitRay,0.0);
    float split = smoothstep(0.0,1.0,ab);
    float width = 0.005+0.019*ab+0.053*bc-0.061*cd+0.41*max(exitRay,0.0);
    float f = dy/width;
    vec3 accent = pigment(h+0.11*x-0.31*clamp(f,-1.0,1.0));
    vec3 color = mix(mix(vec3(0.92,0.97,1.0),vec3(0.48,0.73,0.93),uLight),accent,split);
    float ray = (0.14+0.47*split)*bell(f*1.28)+0.16*bell(f*3.7);
    ray += split*(0.36*line(f+0.71,0.046)+0.29*line(f-0.59,0.04)+0.24*line(f-0.44,0.018));
    ray += (1.0-split)*0.73*line(dy,0.00108);
    float l = min(min(length(q-A),length(q-B)),min(length(q-C),length(q-D)));
    vec3 glint = pigment(h+0.39*x);
    col += lightInk(color)*ray*(1.0-0.38*uLight);
    col += lightInk(glint)*(0.33*bell(l*14.0)+0.14*bell(l*7.8));
    col += bell(l*94.0)*0.69+0.17*bell(l*26.0);
    return col;
}

// Starlight | Drifting layers of pin lights. Each dot stays in its
// own moving cell so its position, size and pulse remain continuous.
vec3 starlight(vec2 p, float t, float h) {
    vec2 q = rotate(-0.36+0.065*sin(0.041*t))*p;
    float x = q.x + 0.054*sin(0.077*t);
    float y = q.y - 0.116*sin(x*4.4+0.076*t) + 0.052*sin(x*6.75-0.061*t);
    float band = length(vec2(x*0.67,y*2.5));
    vec3 col = ground(p,pigment(h+0.10));
    float hue = h + 0.51*x + 0.48*y;
    vec3 ink = pigment(hue)*0.18*bell(band*3.5);
    float white = 0.0;
    for(int i=0; i<4; ++i) {
        float layer = float(i);
        float scale = 16.0*exp2(0.91*layer);
        vec2 cell = q*scale - vec2(0.10*t,0.024*t)*(1.0+0.38*layer);
        vec2 id = floor(cell);
        float rnd = hash12(id+layer*173.0);
        vec2 offset = 0.54*(vec2(hash12(id+71.4),hash12(id-72.7))-0.5);
        vec2 delta = (fract(cell)-0.5)-offset;
        float d = length(delta);
        float radius = 0.017+0.056*rnd*rnd*rnd;
        float px = scale/uResolution.y;
        float width = length(vec2(radius,0.51*px));
        float core = bell(d/width)*sq(radius/width);
        float glow = bell(d/(0.06+radius*1.9))*0.27;
        float pulse = 0.5+0.5*sin(t*(0.18+rnd*0.42)+rnd*62.0);
        float fade = bell(band*(2.28+0.82*layer));
        float power = (0.18+1.9*pulse*pulse)*(0.052+fade);
        vec3 tint = pigment(hue+0.29*(rnd-0.5));
        float edge = 1.0-smoothstep(0.18,0.23,d);
        ink += tint*(core+glow*rnd*rnd)*power*edge;
        white += core*power*(0.22+0.47*rnd)*edge;
    }
    col += mix(ink, 0.79*ink-vec3(max(ink.x,max(ink.y,ink.z))),uLight);
    col += white*(1.0-1.21*uLight);
    return col;
}

vec3 evalPreset(int id, vec2 p, float t, float h) {
    if (id == 0) return spectrum(p,t,h);
    if (id == 1) return aurora(p,t,h);
    if (id == 2) return eclipse(p,t,h);
    if (id == 3) return orbit(p,t,h);
    if (id == 4) return prism(p,t,h);
    return starlight(p,t,h);
}

void main() {
    vec2 p = (vUv-0.5)*vec2(uResolution.x/uResolution.y,1.0);
    vec3 col = evalPreset(uPresetB,p,uTime,uHues.y);
    if (uPresetA != uPresetB && uMix < 1.0) {
        col = mix(evalPreset(uPresetA,p,uTime,uHues.x),col,smoothstep(0.0,1.0,uMix));
    }
    if (uTintMix > 0.0) {
        float value = max(col.r,max(col.g,col.b));
        float chroma = value - min(col.r,min(col.g,col.b));
        col = mix(col,vec3(value-chroma)+chroma*uTint,uTintMix);
    }
    float grain = hash12(gl_FragCoord.xy)-hash12(gl_FragCoord.xy+31.7);
    fragColor = vec4(clamp(col + grain*(1.35/255.0),0.0,1.0),1.0);
}
""".replace(
    "ORBIT_GEOMETRY", ", ".join(f"vec4{ring[:4]}" for ring in ORBIT_RINGS)
).replace(
    "ORBIT_HUES", ", ".join(str(ring[4]) for ring in ORBIT_RINGS)
)

_GL_TRIANGLES = 0x0004


class ShaderWallpaperRenderer:
    """Draw to an OpenGL window or read back an offscreen frame as a QImage."""

    def __init__(self) -> None:
        self._ctx = None
        self._surface = None
        self._prog = None
        self._vao = None
        self._fbo = None
        self._fbo_size: tuple[int, int] = (0, 0)
        self._locs: dict[str, int] = {}
        self._failed = False

    @property
    def available(self) -> bool:
        return not self._failed

    def ensure_initialized(self) -> bool:
        if self._ctx is not None and self._prog is not None:
            return True
        if self._failed:
            return False
        if os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen":
            self._failed = True
            return False
        try:
            from PySide6.QtGui import QGuiApplication, QOffscreenSurface, QOpenGLContext, QSurfaceFormat
            from PySide6.QtOpenGL import QOpenGLShader, QOpenGLShaderProgram, QOpenGLVertexArrayObject

            app = QGuiApplication.instance()
            if app is None or app.platformName().lower() == "offscreen":
                self._failed = True
                return False

            fmt = QSurfaceFormat()
            fmt.setVersion(3, 3)
            fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)

            ctx = QOpenGLContext()
            ctx.setFormat(fmt)
            if not ctx.create():
                log.warning("Shader wallpaper OpenGL 3.3 context creation failed")
                self._failed = True
                return False

            surf = QOffscreenSurface()
            surf.setFormat(ctx.format())
            surf.create()
            if not surf.isValid() or not ctx.makeCurrent(surf):
                log.warning("Shader wallpaper offscreen surface unavailable")
                self._failed = True
                return False

            prog = QOpenGLShaderProgram()
            if not prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Vertex, VERTEX_SHADER_330):
                log.warning("Wallpaper vertex shader compile failed: %s", prog.log())
                ctx.doneCurrent()
                self._failed = True
                return False
            if not prog.addShaderFromSourceCode(QOpenGLShader.ShaderTypeBit.Fragment, FRAGMENT_SHADER_330):
                log.warning("Wallpaper fragment shader compile failed: %s", prog.log())
                ctx.doneCurrent()
                self._failed = True
                return False
            if not prog.link():
                log.warning("Wallpaper shader link failed: %s", prog.log())
                ctx.doneCurrent()
                self._failed = True
                return False

            vao = QOpenGLVertexArrayObject()
            if not vao.create():
                log.warning("Wallpaper VAO creation failed")
                ctx.doneCurrent()
                self._failed = True
                return False

            self._locs = {
                "uVerticalScale": prog.uniformLocation("uVerticalScale"),
                "uResolution": prog.uniformLocation("uResolution"),
                "uTime": prog.uniformLocation("uTime"),
                "uHues": prog.uniformLocation("uHues"),
                "uEclipsePhase": prog.uniformLocation("uEclipsePhase"),
                "uPresetA": prog.uniformLocation("uPresetA"),
                "uPresetB": prog.uniformLocation("uPresetB"),
                "uMix": prog.uniformLocation("uMix"),
                "uLight": prog.uniformLocation("uLight"),
                "uTint": prog.uniformLocation("uTint"),
                "uTintMix": prog.uniformLocation("uTintMix"),
            }
            ctx.doneCurrent()
            self._ctx = ctx
            self._surface = surf
            self._prog = prog
            self._vao = vao
            return True
        except Exception as exc:
            log.warning("Shader wallpaper renderer unavailable: %s", exc)
            self._failed = True
            return False

    def surface_format(self):
        """Use the initialized context's pixel format on a compatible native surface."""
        return self._ctx.format()

    def render_qimage(self, preset: str, width: int, height: int, **options):
        """Read back a top-down frame, or return None if OpenGL is unavailable."""
        return self._render(preset, width, height, window=None, **options)

    def render_window(self, window, preset: str, width: int, height: int, **options) -> bool:
        """Present without creating an FBO, waiting for readback, or copying frame pixels."""
        return self._render(preset, width, height, window=window, **options) is True

    def _render(
        self,
        preset: str,
        width: int,
        height: int,
        *,
        window,
        time_sec: float | None = None,
        hues: tuple[float, float] | None = None,
        eclipse_phase: float | None = None,
        light_mode: float = 0.0,
        preset_from: str | None = None,
        mix: float = 1.0,
        tint_rgb: Tuple[int, int, int] | None = None,
        tint_mix: float = 0.0,
    ):
        if not self.ensure_initialized():
            return None
        try:
            from PySide6.QtOpenGL import QOpenGLFramebufferObject

            slug_b = normalize_wallpaper_style(preset)
            slug_a = normalize_wallpaper_style(preset_from) if preset_from is not None else slug_b
            idx_a = int(WALLPAPER_PRESET_INDEX[slug_a])
            idx_b = int(WALLPAPER_PRESET_INDEX[slug_b])
            w = max(16, int(width))
            h = max(16, int(height))
            t_val = float(STATIC_SIGNATURE_TIMES[slug_b] if time_sec is None else time_sec)
            if eclipse_phase is None:
                eclipse_phase = (t_val * ECLIPSE_ROTATIONS_PER_SECOND) % 1.0
            if hues is None:
                hues = (wallpaper_hue(WALLPAPER_PRESETS[idx_a][2], t_val),
                        wallpaper_hue(WALLPAPER_PRESETS[idx_b][2], t_val))
            l_val = max(0.0, min(1.0, float(light_mode)))
            m_val = max(0.0, min(1.0, float(mix)))

            if tint_rgb is not None and len(tint_rgb) == 3 and tint_mix > 0.001:
                tr = max(0.0, min(1.0, float(tint_rgb[0]) / 255.0))
                tg = max(0.0, min(1.0, float(tint_rgb[1]) / 255.0))
                tb = max(0.0, min(1.0, float(tint_rgb[2]) / 255.0))
                t_mix = max(0.0, min(0.85, float(tint_mix)))
            else:
                tr, tg, tb, t_mix = 0.0, 0.0, 0.0, 0.0

            ctx = self._ctx
            surf = self._surface if window is None else window
            prog = self._prog
            vao = self._vao
            if not ctx.makeCurrent(surf):
                return None
            try:
                if window is None:
                    if self._fbo is None or self._fbo_size != (w, h):
                        self._fbo = QOpenGLFramebufferObject(w, h)
                        self._fbo_size = (w, h)
                    if not self._fbo.isValid() or not self._fbo.bind():
                        return None
                elif not QOpenGLFramebufferObject.bindDefault():
                    return None

                gl = ctx.functions()
                vao.bind()
                if not prog.bind():
                    return None
                gl.glViewport(0, 0, w, h)
                # Always use setUniformValue1f for scalar floats (PySide6 dispatches setUniformValue(int, float) to GLint!).
                locs = self._locs
                prog.setUniformValue1f(locs["uVerticalScale"], -0.5 if window is None else 0.5)
                if locs["uResolution"] >= 0:
                    prog.setUniformValue(locs["uResolution"], float(w), float(h))
                if locs["uTime"] >= 0:
                    prog.setUniformValue1f(locs["uTime"], float(t_val))
                if locs["uHues"] >= 0:
                    prog.setUniformValue(locs["uHues"], *hues)
                prog.setUniformValue1f(locs["uEclipsePhase"], float(eclipse_phase))
                if locs["uPresetA"] >= 0:
                    prog.setUniformValue(locs["uPresetA"], int(idx_a))
                if locs["uPresetB"] >= 0:
                    prog.setUniformValue(locs["uPresetB"], int(idx_b))
                if locs["uMix"] >= 0:
                    prog.setUniformValue1f(locs["uMix"], float(m_val))
                if locs["uLight"] >= 0:
                    prog.setUniformValue1f(locs["uLight"], float(l_val))
                if locs["uTint"] >= 0:
                    prog.setUniformValue(locs["uTint"], float(tr), float(tg), float(tb))
                if locs["uTintMix"] >= 0:
                    prog.setUniformValue1f(locs["uTintMix"], float(t_mix))
                gl.glDrawArrays(_GL_TRIANGLES, 0, 3)
                prog.release()
                vao.release()
                if window is not None:
                    if gl.glGetError():
                        return None
                    ctx.swapBuffers(window)
                    return True
                self._fbo.release()
                return self._fbo.toImage(False)
            finally:
                ctx.doneCurrent()
        except Exception as exc:
            log.warning("Shader wallpaper render failed: %s", exc)
            return None

    def cleanup(self) -> None:
        if self._ctx is None:
            return
        try:
            if self._surface is not None and self._ctx.makeCurrent(self._surface):
                if self._fbo is not None:
                    self._fbo = None
                    self._fbo_size = (0, 0)
                if self._vao is not None:
                    self._vao.destroy()
                    self._vao = None
                if self._prog is not None:
                    self._prog.removeAllShaders()
                    self._prog = None
                self._ctx.doneCurrent()
        except Exception:
            pass
        self._ctx = None
        if self._surface is not None:
            try:
                self._surface.destroy()
            except Exception:
                pass
            self._surface = None
        self._locs = {}
