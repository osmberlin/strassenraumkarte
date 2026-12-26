#!/usr/bin/env python3
"""Exact antialiasing for lines.

MapLibre's edge ramp is one pixel wide whatever the direction, and for lines thinner than a
pixel the tent it leaves is too narrow: the line breaks up into dashes. Here the alpha is the
area of the pixel that the line really covers (a box filter: difference of the integrated
trapezoid that a unit pixel projects onto the line normal), as Qt's rasteriser computes it,
also for lines thinner than a pixel.
"""
from patchlib import edit_shader

OLD = "float alpha=clamp(min(dist-(v_width2.t-blur2),v_width2.s-dist)/blur2,0.0,1.0);"
NEW = OLD + (
    "highp float cov_o=v_width2.s*u_device_pixel_ratio;"
    "highp float cov_s=(abs(v_normal.x)<0.001 ? v_normal.y : length(v_normal))*cov_o;"
    "highp vec2 cov_n=abs(vec2(dFdx(cov_s),dFdy(cov_s)));"
    "if (blur==0.0 && v_width2.t==0.0) {"
    "cov_n=cov_n.x+cov_n.y>0.0 ? normalize(cov_n) : vec2(1.0,0.0);"
    "highp float cov_h=max(cov_o-0.75,0.0);"
    "highp float cov_a=0.5*abs(cov_n.x-cov_n.y);highp float cov_b=0.5*(cov_n.x+cov_n.y);highp float cov_k=1.0/max(cov_n.x,cov_n.y);"
    "highp vec2 cov_t=abs(cov_s)+vec2(cov_h,-cov_h);highp vec2 cov_m=abs(cov_t);highp vec2 cov_q=max(cov_b-cov_m,0.0);"
    "highp vec2 cov_f=mix(0.5+cov_k*cov_m,1.0-cov_k*cov_q*cov_q/(2.0*max(cov_b-cov_a,0.0001)),step(cov_a,cov_m));"
    "cov_f=mix(1.0-cov_f,cov_f,step(0.0,cov_t));"
    "alpha=clamp(cov_f.x-cov_f.y,0.0,1.0);}")
for name in ["line", "lineGradient", "linePattern", "lineSDF", "lineGradientSDF"]:
    edit_shader(
        name,
        (OLD, NEW),
        # Room for the filter: 0.75 px (> half a pixel diagonal) instead of 0.5 px on each side.
        ("float ANTIALIASING=1.0/u_device_pixel_ratio/2.0;",
         "float ANTIALIASING=(blur==0.0 && gapwidth==0.0 ? 1.5 : 1.0)/u_device_pixel_ratio/2.0;"),
    )
