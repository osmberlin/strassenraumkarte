#!/usr/bin/env python3
"""Exact antialiasing for lines, replaces the block of `apply-hairline-coverage.py`.

MapLibre's edge ramp is one pixel wide whatever the direction, and for lines thinner than a
pixel the tent it leaves is too narrow: the line breaks up into dashes. Here the alpha is the
area of the pixel that the line really covers (a box filter: difference of the integrated
trapezoid that a unit pixel projects onto the line normal), as Qt's rasteriser computes it.
Lines below one pixel keep Qt's ink w*(2-w).

Usage, from vector/: bun patch maplibre-gl@6.0.0 && python3 patches/tools/apply-exact-line-coverage.py
  && bun patch --commit node_modules/maplibre-gl
"""
import re
from pathlib import Path

dev = Path("node_modules/maplibre-gl/dist/maplibre-gl-dev.mjs")
text = dev.read_text()

OLD = ("if (blur==0.0 && v_width2.t==0.0) {float hairline_o=v_width2.s*u_device_pixel_ratio;float hairline_w=max(2.0*hairline_o-1.0,0.0);"
       "if (hairline_w<1.0) {alpha=min(alpha*hairline_w*(2.0-hairline_w)/(hairline_o*hairline_o),1.0);}}")
NEW = ("highp float cov_o=v_width2.s*u_device_pixel_ratio;"
       "highp float cov_s=(abs(v_normal.x)<0.001 ? v_normal.y : length(v_normal))*cov_o;"
       "highp vec2 cov_n=abs(vec2(dFdx(cov_s),dFdy(cov_s)));"
       "if (blur==0.0 && v_width2.t==0.0) {"
       "cov_n=cov_n.x+cov_n.y>0.0 ? normalize(cov_n) : vec2(1.0,0.0);"
       "highp float cov_h=max(cov_o-0.75,0.0);"
       "highp float cov_a=0.5*abs(cov_n.x-cov_n.y);highp float cov_b=0.5*(cov_n.x+cov_n.y);highp float cov_k=1.0/max(cov_n.x,cov_n.y);"
       "highp vec2 cov_t=abs(cov_s)+vec2(cov_h,-cov_h);highp vec2 cov_m=abs(cov_t);highp vec2 cov_q=max(cov_b-cov_m,0.0);"
       "highp vec2 cov_f=mix(0.5+cov_k*cov_m,1.0-cov_k*cov_q*cov_q/(2.0*max(cov_b-cov_a,0.0001)),step(cov_a,cov_m));"
       "cov_f=mix(1.0-cov_f,cov_f,step(0.0,cov_t));"
       "alpha=clamp((cov_f.x-cov_f.y)*max(1.0,2.0-2.0*cov_h),0.0,1.0);}")
n = text.count(OLD)
assert n == 5, n
text = text.replace(OLD, NEW)

# Room for the filter: 0.75 px (> half a pixel diagonal) instead of 0.5 px on each side.
programs = re.findall(r"^\t(?:line|lineGradient|linePattern|lineSDF|lineGradientSDF): prepare\(.*$", text, re.M)
assert len(programs) == 5
for p in programs:
    old = "float ANTIALIASING=1.0/u_device_pixel_ratio/2.0;"
    assert p.count(old) == 1
    text = text.replace(p, p.replace(old, "float ANTIALIASING=(blur==0.0 && gapwidth==0.0 ? 1.5 : 1.0)/u_device_pixel_ratio/2.0;"))
dev.write_text(text)
print("ok")
