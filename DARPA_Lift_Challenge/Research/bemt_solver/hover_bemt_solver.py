#!/usr/bin/env python3
"""
3D Hover BEMT Solver for Multi-Re XFLR5 Airfoil Polars
Baseline: DARPA Lift Challenge 2 (R = 2.0 m, 2 blades, V_tip = 110 m/s, T = 1270.06 N)

Usage:
  1) Export your VR-7 (or NACA 23012 / VR-12) polars from XFLR5:
       Polars -> Export All Polars -> save .txt or .csv files into a folder (e.g., ./polars)
  2) Run on your exported polars:
       python hover_bemt_solver.py --polar-dir ./polars
  3) Run immediately with built-in VR-7 demo data (to test before exporting):
       python hover_bemt_solver.py --demo
  4) Add --plot to save a 4-panel engineering plot (bemt_results.png).
"""

import argparse
import glob
import os
import re
import numpy as np
import pandas as pd
from scipy.optimize import brentq


# ==============================================================================
# 1. BASELINE ROTOR & ENVIRONMENTAL CONSTANTS (EDIT THESE FOR YOUR DESIGN)
# ==============================================================================
CONFIG = {
    # Environment (25 C, 101325 Pa)
    "rho": 1.184,            # Air density [kg/m^3]
    "mu": 1.837e-5,          # Dynamic viscosity [Pa*s]
    "a_sound": 346.1,        # Speed of sound [m/s]

    # Rotor Geometry
    "R": 2.0,                # Rotor radius [m]
    "r_root_frac": 0.15,     # Root cutout fraction (r_0 / R)
    "N_blades": 2,           # Number of blades
    "chord": 0.205,          # Constant blade chord [m] (sigma ~ 0.0652)
    "n_stations": 35,        # Number of radial BEMT elements

    # Operating Point
    "V_tip": 110.0,          # Tip speed [m/s] (~525.2 RPM at R = 2.0 m)
    "T_target": 1270.06,     # Required total hover thrust [N] (~285.5 lbf)

    # Airfoil Design Target
    "alpha_design_deg": 5.5, # Starting target AoA [deg] (near VR-7 peak Cl/Cd)
    "cd_roughness_factor": 1.15, # Multiplier on 2D XFOIL Cd for 3D/surface roughness
}


# ==============================================================================
# 2. XFLR5 POLAR PARSER & MULTI-RE INTERPOLATOR
# ==============================================================================
def _parse_re_from_text_or_name(text: str, filename: str) -> float:
    """Extract Reynolds number from XFLR5 header or filename."""
    # Example XFLR5 header: "Re =   1.050 e 6" or "Re = 1.050e6"
    m = re.search(r"Re\s*=\s*([0-9]+(?:\.[0-9]+)?)\s*[eE]\s*([+-]?[0-9]+)", text)
    if m:
        return float(m.group(1)) * (10.0 ** int(m.group(2)))

    # Example filename: "T1_Re0.600_M0.25_N9.0.txt" or "...Re1.500..."
    m = re.search(r"Re([0-9]+(?:\.[0-9]+)?)", os.path.basename(filename))
    if m:
        val = float(m.group(1))
        return val * 1e6 if val < 100.0 else val

    raise ValueError(f"Could not detect Reynolds number in {filename}")


def load_xflr5_polar_file(filepath: str):
    """Load a single XFLR5 exported polar (.txt or .csv)."""
    with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
        lines = f.readlines()

    full_header = "".join(lines[:15])
    re_val = _parse_re_from_text_or_name(full_header, filepath)

    header_idx = None
    col_names = None
    is_csv = filepath.lower().endswith(".csv")

    for i, line in enumerate(lines):
        low = line.lower()
        if "alpha" in low and "cl" in low and "cd" in low:
            header_idx = i
            if "," in line:
                is_csv = True
                col_names = [c.strip().lower() for c in line.split(",") if c.strip()]
            else:
                col_names = [c.strip().lower() for c in line.split()]
            break

    if header_idx is None:
        raise ValueError(f"Could not find 'alpha CL CD' header in {filepath}")

    rows = []
    for line in lines[header_idx + 1:]:
        s = line.strip()
        if not s or set(s).issubset({"-", "=", " ", ","}):
            continue
        parts = [p.strip() for p in (s.split(",") if is_csv else s.split()) if p.strip()]
        if len(parts) < 3:
            continue
        try:
            vals = [float(p) for p in parts[:len(col_names)]]
            rows.append(vals)
        except ValueError:
            continue

    if not rows:
        raise ValueError(f"No numeric polar rows found in {filepath}")

    df = pd.DataFrame(rows, columns=col_names[:len(rows[0])])
    df = df.sort_values("alpha").drop_duplicates("alpha").reset_index(drop=True)

    return {
        "Re": re_val,
        "alpha": df["alpha"].to_numpy(dtype=float),
        "cl": df["cl"].to_numpy(dtype=float),
        "cd": df["cd"].to_numpy(dtype=float),
        "cm": df["cm"].to_numpy(dtype=float) if "cm" in df.columns else np.zeros(len(df)),
        "file": os.path.basename(filepath),
    }


class MultiRePolarTable:
    """Interpolates 2D airfoil (Cl, Cd, Cm) across both alpha and Reynolds number."""

    def __init__(self, polars: list, cd_factor: float = 1.0):
        self.polars = sorted(polars, key=lambda p: p["Re"])
        self.re_values = np.array([p["Re"] for p in self.polars], dtype=float)
        self.cd_factor = cd_factor

    @classmethod
    def from_directory(cls, polar_dir: str, cd_factor: float = 1.0):
        files = sorted(
            glob.glob(os.path.join(polar_dir, "*.txt"))
            + glob.glob(os.path.join(polar_dir, "*.csv"))
        )
        if not files:
            raise FileNotFoundError(f"No .txt or .csv polar files found in '{polar_dir}'")
        polars = []
        for fp in files:
            try:
                polars.append(load_xflr5_polar_file(fp))
            except Exception as exc:
                print(f"[Warning] Skipping {os.path.basename(fp)}: {exc}")
        if not polars:
            raise RuntimeError(f"Failed to parse any valid XFLR5 polars in '{polar_dir}'")
        return cls(polars, cd_factor=cd_factor)

    @classmethod
    def vr7_demo(cls, cd_factor: float = 1.0):
        """Synthetic VR-7-like multi-Re polars for immediate testing."""
        alpha = np.linspace(-4.0, 18.0, 45)
        polars = []
        for re_val in [3.0e5, 6.0e5, 9.0e5, 1.2e6, 1.5e6]:
            re_scale = np.log10(re_val / 3.0e5) / np.log10(1.5e6 / 3.0e5)
            cl_lin = 0.108 * (alpha + 1.8)
            cl_max = 1.38 + 0.20 * re_scale
            alpha_stall = 12.2 + 1.6 * re_scale
            # Smooth stall roll-off
            stall_drop = np.where(
                alpha > alpha_stall,
                0.045 * (alpha - alpha_stall) ** 1.6,
                0.0,
            )
            cl = np.minimum(cl_lin, cl_max) - stall_drop
            cd_min = 0.0092 - 0.0026 * re_scale
            cd = cd_min + 0.0055 * (cl - 0.65) ** 2 + np.where(
                alpha > alpha_stall, 0.015 * (alpha - alpha_stall) ** 1.5, 0.0
            )
            cm = -0.048 + 0.0012 * alpha - np.where(alpha > alpha_stall, 0.01 * (alpha - alpha_stall), 0.0)
            polars.append({"Re": re_val, "alpha": alpha, "cl": cl, "cd": cd, "cm": cm, "file": f"demo_VR7_Re{re_val/1e6:.2f}M"})
        return cls(polars, cd_factor=cd_factor)

    def _eval_single(self, polar, alpha_deg: float):
        cl = float(np.interp(alpha_deg, polar["alpha"], polar["cl"]))
        cd = float(np.interp(alpha_deg, polar["alpha"], polar["cd"])) * self.cd_factor
        cm = float(np.interp(alpha_deg, polar["alpha"], polar["cm"]))
        return cl, cd, cm

    def lookup(self, alpha_deg: float, re_val: float):
        """Return (Cl, Cd, Cm) interpolated linearly in Re and alpha."""
        if len(self.polars) == 1 or re_val <= self.re_values[0]:
            return self._eval_single(self.polars[0], alpha_deg)
        if re_val >= self.re_values[-1]:
            return self._eval_single(self.polars[-1], alpha_deg)

        idx = int(np.searchsorted(self.re_values, re_val)) - 1
        re_lo, re_hi = self.re_values[idx], self.re_values[idx + 1]
        w = (re_val - re_lo) / (re_hi - re_lo)

        cl0, cd0, cm0 = self._eval_single(self.polars[idx], alpha_deg)
        cl1, cd1, cm1 = self._eval_single(self.polars[idx + 1], alpha_deg)
        return (
            cl0 + w * (cl1 - cl0),
            cd0 + w * (cd1 - cd0),
            cm0 + w * (cm1 - cm0),
        )


# ==============================================================================
# 3. 3D HOVER BEMT SOLVER (PRANDTL TIP + ROOT LOSS)
# ==============================================================================
def prandtl_loss_factor(x: float, x_root: float, N_blades: int, phi_rad: float) -> float:
    """Combined Prandtl tip and root loss factor F(x)."""
    sin_phi = max(abs(np.sin(phi_rad)), 1e-4)
    f_tip = 0.5 * N_blades * (1.0 - x) / (x * sin_phi)
    F_tip = (2.0 / np.pi) * np.arccos(np.clip(np.exp(-f_tip), 0.0, 1.0))

    f_root = 0.5 * N_blades * (x - x_root) / (x * sin_phi)
    F_root = (2.0 / np.pi) * np.arccos(np.clip(np.exp(-f_root), 0.0, 1.0))
    return max(F_tip * F_root, 1e-3)


def solve_hover_bemt_design_alpha(cfg: dict, polar_table: MultiRePolarTable, alpha_target_deg: float):
    """
    Design mode: holds every radial station at alpha_target_deg and solves
    coupled momentum + blade-element equations for local inflow phi(r) and
    required blade twist theta(r) = alpha_target + phi(r).
    """
    rho = cfg["rho"]
    mu = cfg["mu"]
    R = cfg["R"]
    N_b = cfg["N_blades"]
    c = cfg["chord"]
    V_tip = cfg["V_tip"]
    omega = V_tip / R
    x_root = cfg["r_root_frac"]
    sigma_local = (N_b * c) / (np.pi * R)

    # Radial element centers (avoid exact endpoints x_root and 1.0 where F -> 0)
    edges = np.linspace(x_root, 1.0, cfg["n_stations"] + 1)
    x_mid = 0.5 * (edges[:-1] + edges[1:])
    dx = edges[1:] - edges[:-1]
    dr = dx * R

    rows = []
    for x, d_r in zip(x_mid, dr):
        r = x * R
        V_tan = omega * r
        Re_local = rho * V_tan * c / mu
        cl, cd, cm = polar_table.lookup(alpha_target_deg, Re_local)

        # Residual matching blade-element thrust dT and momentum thrust dT in hover:
        #   dT_BE   = 0.5 * rho * (V_tan / cos(phi))^2 * N_b * c * (Cl*cos(phi) - Cd*sin(phi)) * dr
        #   dT_mom  = 4 * pi * rho * r * F * v_i^2 * dr,  where v_i = V_tan * tan(phi)
        # Dividing both by (rho * V_tan^2 * dr) gives:
        #   (sigma_local / (8 * x)) * (Cl*cos(phi) - Cd*sin(phi)) / cos^2(phi) - F(phi) * tan^2(phi) = 0
        def residual(phi):
            F = prandtl_loss_factor(x, x_root, N_b, phi)
            cos_p = np.cos(phi)
            sin_p = np.sin(phi)
            tan_p = sin_p / cos_p
            lhs = (sigma_local / (8.0 * x)) * (cl * cos_p - cd * sin_p) / (cos_p ** 2)
            rhs = F * (tan_p ** 2)
            return lhs - rhs

        phi_rad = brentq(residual, 1e-4, np.radians(55.0), xtol=1e-7)
        F_val = prandtl_loss_factor(x, x_root, N_b, phi_rad)

        phi_deg = np.degrees(phi_rad)
        theta_deg = alpha_target_deg + phi_deg

        v_i = V_tan * np.tan(phi_rad)
        V_res = np.hypot(V_tan, v_i)
        q_dyn = 0.5 * rho * V_res ** 2

        # Forces per unit span (for ALL blades combined, and per single blade)
        dL_dr_1b = q_dyn * c * cl
        dD_dr_1b = q_dyn * c * cd
        dT_dr_1b = dL_dr_1b * np.cos(phi_rad) - dD_dr_1b * np.sin(phi_rad)
        dQ_dr_1b = (dL_dr_1b * np.sin(phi_rad) + dD_dr_1b * np.cos(phi_rad)) * r
        dM_pitch_dr_1b = q_dyn * (c ** 2) * cm

        rows.append({
            "r_m": r,
            "r_over_R": x,
            "chord_m": c,
            "Re": Re_local,
            "F_prandtl": F_val,
            "theta_deg": theta_deg,
            "phi_deg": phi_deg,
            "alpha_deg": alpha_target_deg,
            "v_i_m_s": v_i,
            "Cl": cl,
            "Cd": cd,
            "Cm": cm,
            "Cl_over_Cd": cl / max(cd, 1e-6),
            "dT_dr_total_N_m": N_b * dT_dr_1b,
            "dT_dr_1blade_N_m": dT_dr_1b,
            "dQ_dr_total_Nm_m": N_b * dQ_dr_1b,
            "dM_pitch_1blade_Nm_m": dM_pitch_dr_1b,
            "dr_m": d_r,
        })

    df = pd.DataFrame(rows)

    T_total = float(np.sum(df["dT_dr_total_N_m"] * df["dr_m"]))
    Q_total = float(np.sum(df["dQ_dr_total_Nm_m"] * df["dr_m"]))
    P_total = Q_total * omega

    A_disk = np.pi * R ** 2
    C_T = T_total / (rho * A_disk * V_tip ** 2)
    C_Q = Q_total / (rho * A_disk * R * V_tip ** 2)
    C_P = P_total / (rho * A_disk * V_tip ** 3)
    P_ideal = (T_total ** 1.5) / np.sqrt(2.0 * rho * A_disk)
    FM = P_ideal / P_total if P_total > 0 else 0.0

    summary = {
        "T_N": T_total,
        "T_lbf": T_total / 4.4482216,
        "Q_Nm": Q_total,
        "P_kW": P_total / 1000.0,
        "P_ideal_kW": P_ideal / 1000.0,
        "FM": FM,
        "C_T": C_T,
        "C_Q": C_Q,
        "C_P": C_P,
        "solidity": sigma_local,
        "RPM": omega * 60.0 / (2.0 * np.pi),
        "V_tip_m_s": V_tip,
        "M_tip": V_tip / cfg["a_sound"],
        "alpha_design_deg": alpha_target_deg,
        "washout_deg": float(df["theta_deg"].iloc[-1] - df["theta_deg"].iloc[0]),
        "root_bending_1blade_Nm": float(np.sum(df["dT_dr_1blade_N_m"] * df["r_m"] * df["dr_m"])),
        "pitch_moment_1blade_Nm": float(np.sum(df["dM_pitch_1blade_Nm_m"] * df["dr_m"])),
    }
    return summary, df


def trim_to_target_thrust(cfg: dict, polar_table: MultiRePolarTable):
    """Find the constant design AoA that hits cfg['T_target'] exactly."""
    def thrust_err(alpha_deg):
        s, _ = solve_hover_bemt_design_alpha(cfg, polar_table, alpha_deg)
        return s["T_N"] - cfg["T_target"]

    alpha_trim = brentq(thrust_err, 0.5, 11.5, xtol=1e-4)
    return solve_hover_bemt_design_alpha(cfg, polar_table, alpha_trim)


# ==============================================================================
# 4. OPTIONAL PLOTTING & CLI ENTRYPOINT
# ==============================================================================
def save_plots(df: pd.DataFrame, summary: dict, out_path: str = "bemt_results.png"):
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(2, 2, figsize=(11, 8))
    fig.suptitle(
        f"3D Hover BEMT — {CONFIG['N_blades']} Blades, R={CONFIG['R']} m, c={CONFIG['chord']*100:.1f} cm, "
        f"T={summary['T_N']:.0f} N, P={summary['P_kW']:.2f} kW (FM={summary['FM']:.3f})",
        fontsize=11,
        fontweight="bold",
    )

    r_R = df["r_over_R"]

    ax = axes[0, 0]
    ax.plot(r_R, df["theta_deg"], label="Blade Twist $\\theta(r)$", lw=2)
    ax.plot(r_R, df["phi_deg"], label="Inflow Angle $\\phi(r)$", ls="--")
    ax.plot(r_R, df["alpha_deg"], label="Effective AoA $\\alpha(r)$", ls=":")
    ax.set_xlabel("Radial Station r/R")
    ax.set_ylabel("Angle [deg]")
    ax.set_title("Blade Twist & Inflow Schedule")
    ax.grid(True, alpha=0.3)
    ax.legend()

    ax = axes[0, 1]
    ax.plot(r_R, df["Cl"], color="tab:blue", lw=2, label="$C_l$")
    ax2 = ax.twinx()
    ax2.plot(r_R, df["Cl_over_Cd"], color="tab:orange", lw=2, ls="--", label="$C_l/C_d$")
    ax.set_xlabel("Radial Station r/R")
    ax.set_ylabel("$C_l$", color="tab:blue")
    ax2.set_ylabel("$C_l / C_d$", color="tab:orange")
    ax.set_title("Local Aerodynamics Along Span")
    ax.grid(True, alpha=0.3)

    ax = axes[1, 0]
    ax.plot(r_R, df["dT_dr_1blade_N_m"], lw=2, label="Thrust $dT/dr$ [N/m] (1 blade)")
    ax.set_xlabel("Radial Station r/R")
    ax.set_ylabel("Spanwise Thrust [N/m]")
    ax.set_title("Single-Blade Thrust Loading (for Spar FEA)")
    ax.grid(True, alpha=0.3)
    ax.legend()

    ax = axes[1, 1]
    ax.plot(r_R, df["dM_pitch_1blade_Nm_m"], color="tab:red", lw=2, label="Pitching Moment $dM/dr$ [Nm/m]")
    ax.set_xlabel("Radial Station r/R")
    ax.set_ylabel("Torsional Load [Nm/m]")
    ax.set_title("Single-Blade Aerodynamic Pitching Moment")
    ax.grid(True, alpha=0.3)
    ax.legend()

    plt.tight_layout()
    plt.savefig(out_path, dpi=180)
    print(f"Saved plots to: {out_path}")


def main():
    parser = argparse.ArgumentParser(description="3D Hover BEMT Solver for XFLR5 Polars")
    parser.add_argument("--polar-dir", type=str, default=None, help="Folder containing XFLR5 .txt/.csv polar files")
    parser.add_argument("--demo", action="store_true", help="Run with built-in VR-7 demo polars")
    parser.add_argument("--trim", action="store_true", default=True, help="Trim design AoA to hit T_target exactly (default: True)")
    parser.add_argument("--no-trim", dest="trim", action="store_false", help="Hold CONFIG['alpha_design_deg'] fixed instead of trimming")
    parser.add_argument("--plot", action="store_true", help="Save a 4-panel plot to bemt_results.png")
    parser.add_argument("--out-csv", type=str, default="bemt_blade_schedule.csv", help="Output CSV filename")
    args = parser.parse_args()

    if args.polar_dir:
        polar_table = MultiRePolarTable.from_directory(args.polar_dir, cd_factor=CONFIG["cd_roughness_factor"])
        source_label = f"{len(polar_table.polars)} XFLR5 polars from '{args.polar_dir}'"
    else:
        if not args.demo:
            print("[Info] No --polar-dir supplied; running with built-in VR-7 demo polars.")
        polar_table = MultiRePolarTable.vr7_demo(cd_factor=CONFIG["cd_roughness_factor"])
        source_label = "Built-in VR-7 demo polars (Re 0.30M - 1.50M)"

    if args.trim:
        summary, df = trim_to_target_thrust(CONFIG, polar_table)
    else:
        summary, df = solve_hover_bemt_design_alpha(CONFIG, polar_table, CONFIG["alpha_design_deg"])

    print("\n" + "=" * 68)
    print("  3D HOVER BEMT RESULTS (PRANDTL TIP + ROOT LOSS)")
    print("=" * 68)
    print(f"  Polar Source       : {source_label}")
    print(f"  Rotor Geometry     : {CONFIG['N_blades']} blades | R = {CONFIG['R']:.2f} m | c = {CONFIG['chord']*100:.1f} cm | sigma = {summary['solidity']:.4f}")
    print(f"  Speed              : V_tip = {summary['V_tip_m_s']:.1f} m/s | RPM = {summary['RPM']:.1f} | M_tip = {summary['M_tip']:.3f}")
    print("-" * 68)
    print(f"  Total Thrust (T)   : {summary['T_N']:.2f} N  ({summary['T_lbf']:.1f} lbf)")
    print(f"  Shaft Torque (Q)   : {summary['Q_Nm']:.2f} N*m")
    print(f"  Hover Power (P)    : {summary['P_kW']:.2f} kW  (Ideal: {summary['P_ideal_kW']:.2f} kW)")
    print(f"  Figure of Merit    : {summary['FM']:.3f}")
    print(f"  Coefficients       : C_T = {summary['C_T']:.6f} | C_Q = C_P = {summary['C_Q']:.6f}")
    print("-" * 68)
    print(f"  Design AoA (alpha) : {summary['alpha_design_deg']:.2f} deg")
    print(f"  Total Blade Washout: {summary['washout_deg']:.2f} deg (root to tip)")
    print(f"  Root Flap Moment   : {summary['root_bending_1blade_Nm']:.1f} N*m (per blade, aerodynamic)")
    print(f"  Total Pitch Moment : {summary['pitch_moment_1blade_Nm']:.2f} N*m (per blade, nose-down)")
    print("=" * 68)

    # Print key CAD stations
    sample_idx = np.linspace(0, len(df) - 1, 8, dtype=int)
    cols = ["r_m", "r_over_R", "Re", "theta_deg", "phi_deg", "Cl", "Cd", "dT_dr_1blade_N_m"]
    print("\nSample Blade Twist & Load Schedule (for CAD / FEA):")
    print(df.iloc[sample_idx][cols].to_string(index=False, float_format=lambda x: f"{x:8.3f}" if x < 1000 else f"{x:9.0f}"))

    df.to_csv(args.out_csv, index=False)
    print(f"\nExported full {len(df)}-station schedule to: {args.out_csv}")

    if args.plot:
        save_plots(df, summary)


if __name__ == "__main__":
    main()
