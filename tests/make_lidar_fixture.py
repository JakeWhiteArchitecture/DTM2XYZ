#!/usr/bin/env python3
"""
Generate a synthetic 1 m LIDAR-style fixture: two adjacent 1 km tiles at 1 m
post spacing (1000x1000), in the same ESRI ASCII / EPSG:27700 form the EA
National LIDAR Programme DTM ships in. Used to verify the pipeline is truly
resolution-agnostic (parse, index, seamless stitch, bake, contour, export).

Writes tests/fixtures_lidar/terrain50/*.asc  (loose .asc, like an unzipped EA download)
"""
import math
import os

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "fixtures_lidar", "terrain50")
N = 1000          # posts per side (1 km at 1 m)
CS = 1.0


def elevation(e, n):
    # cheap but detailed: broad slope + ridge + fine 1 m-scale ripples + a scarp
    x = (e - 533000) / 100.0
    y = (n - 124000) / 100.0
    base = 60.0 + 6.0 * math.sin(y * 0.6) - 3.0 * math.cos(x * 0.4)
    ripple = 1.2 * math.sin(e * 0.25) * math.cos(n * 0.22)   # ~25 m wavelength detail
    fine = 0.4 * math.sin(e * 1.1 + n * 0.9)                 # ~6 m detail LIDAR would catch
    scarp = 4.0 / (1.0 + math.exp(-(e - 533500) / 3.0))      # a sharp bank
    return base + ripple + fine + scarp


def make_asc(path, xll, yll):
    with open(path, "w") as f:
        f.write("ncols        %d\n" % N)
        f.write("nrows        %d\n" % N)
        f.write("xllcorner    %.1f\n" % xll)
        f.write("yllcorner    %.1f\n" % yll)
        f.write("cellsize     %.1f\n" % CS)
        f.write("NODATA_value -9999\n")
        for row in range(N):
            nn = yll + (N - 1 - row + 0.5) * CS
            f.write(" ".join("%.2f" % elevation(xll + (c + 0.5) * CS, nn) for c in range(N)))
            f.write("\n")
    print("wrote", os.path.relpath(path, HERE), "(1000x1000 @ 1 m)")


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    make_asc(os.path.join(OUT, "TQ3324_1m.asc"), 533000.0, 124000.0)
    make_asc(os.path.join(OUT, "TQ3424_1m.asc"), 534000.0, 124000.0)
    print("1 m LIDAR fixture ready at", OUT)
