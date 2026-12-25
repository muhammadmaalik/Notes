// =============================================================================
// 3D Hover BEMT Solver for Multi-Re XFLR5 Airfoil Polars (C++17)
// Migrated from hover_bemt_solver.py (zero external dependencies)
// Baseline: DARPA Lift Challenge 2 (R = 2.0 m, 2 blades, V_tip = 110 m/s, T = 1270.06 N)
//
// Compile (Linux / Fedora):
//   g++ -std=c++17 -O2 -Wall -Wextra hover_bemt_solver.cpp -o hover_bemt_solver
//
// Usage:
//   1) Run on your exported XFLR5 VR-7 polars:
//        ./hover_bemt_solver --polar-dir ./vr7_polars
//   2) Run immediately with built-in VR-7 demo polars:
//        ./hover_bemt_solver --demo
//   3) Optional flags:
//        --no-trim              Hold Config::alpha_design_deg fixed instead of trimming
//        --out-csv <filename>   Output CSV path (default: bemt_blade_schedule.csv)
// =============================================================================

#include <algorithm>
#include <cctype>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iomanip>
#include <iostream>
#include <regex>
#include <sstream>
#include <stdexcept>
#include <string>
#include <tuple>
#include <vector>

namespace fs = std::filesystem;

constexpr double PI = 3.14159265358979323846;

inline double deg_to_rad(double deg) { return deg * (PI / 180.0); }
inline double rad_to_deg(double rad) { return rad * (180.0 / PI); }

// Constants and Declared Variables

struct Config {
    // Environment (25 C, 101325 Pa)
    double rho = 1.184;               // Air density [kg/m^3] -- Calculated refer to the Airfoil Research pdf on https://github.com/muhammadmaalik/Notes/DARPA_Lift_Challenge/Research/
    double mu = 1.837e-5;             // Dynamic viscosity [Pa*s] Using Sutherland's Dynamic viscosity.
    double a_sound = 346.1;           // Speed of sound [m/s] -- Assuming temperature being ~ 25°C

    // Rotor Geometry
    double R = 2.0;                   // Rotor radius [m] -- Full blade being 4 meters
    double r_root_frac = 0.15;        // Root cutout fraction (r_0 / R) -- This is considering the hub takes up 15% of the total blade area.
    int N_blades = 2;                 // Number of blades
    double chord = 0.205;             // Constant blade chord [m] (sigma ~ 0.0653) -- the blade chord length in meters.
    int n_stations = 400;              // Number of radial BEMT elements -- 400 sections of the blade, breaking the total blade in 400 pieces and solving for the thurst, lift, drag and                                                               //                                    other variables for each piece. keeping the sections at ~ 60-100 will give virtually same answers, but ehhh I guess, I have a strong computer                                                  //                                    why not push it to it's limits. Although this type of computation is not even a sweat for my CPU.

    // Operating Point
    double V_tip = 110.0;             // Tip speed [m/s] (~525.2 RPM at R = 2.0 m) -- The reason 110 m/s was chosen as the v_tip is explained inside the airfoil_research.pdf
    double T_target = 1270.06;        // Required total hover thrust [N] (~285.5 lbf) -- details and calculations in airfoil_research.pdf

    // Airfoil Design Target
    double alpha_design_deg = 5.5;    // Starting target AoA [deg] -- 5.5° was chosen because at this angle of attack the ratio Cl/Cd was at peak.
    double cd_roughness_factor = 1.15;// Multiplier on 2D XFOIL Cd for 3D/surface roughness
};

double linear_interp(double x, const std::vector<double>& xs, const std::vector<double>& ys) {
    if (xs.empty()) return 0.0;
    if (x <= xs.front()) return ys.front();
    if (x >= xs.back()) return ys.back();

    auto it = std::lower_bound(xs.begin(), xs.end(), x);
    size_t idx = static_cast<size_t>(std::distance(xs.begin(), it));
    if (idx == 0) return ys[0];

    double x0 = xs[idx - 1], x1 = xs[idx];
    double y0 = ys[idx - 1], y1 = ys[idx];
    double w = (x - x0) / (x1 - x0);
    return y0 + w * (y1 - y0);
}

// Brent's method root finder (C++ equivalent of scipy.optimize.brentq)
double brentq(const std::function<double(double)>& f, double a, double b,
              double xtol = 1e-7, int max_iter = 200) {
    double fa = f(a);
    double fb = f(b);
    if (fa == 0.0) return a;
    if (fb == 0.0) return b;
    if (fa * fb > 0.0) {
        throw std::runtime_error("brentq: root is not bracketed on [a, b]");
    }

    double c = a, fc = fa;
    double d = b - a, e = d;

    for (int iter = 0; iter < max_iter; ++iter) {
        if ((fb > 0.0 && fc > 0.0) || (fb < 0.0 && fc < 0.0)) {
            c = a;
            fc = fa;
            d = e = b - a;
        }
        if (std::abs(fc) < std::abs(fb)) {
            a = b; b = c; c = a;
            fa = fb; fb = fc; fc = fa;
        }

        double tol1 = 2.0 * 2.220446049250313e-16 * std::abs(b) + 0.5 * xtol;
        double xm = 0.5 * (c - b);
        if (std::abs(xm) <= tol1 || fb == 0.0) {
            return b;
        }

        if (std::abs(e) >= tol1 && std::abs(fa) > std::abs(fb)) {
            double s = fb / fa;
            double p = 0.0, q = 0.0;
            if (a == c) {
                p = 2.0 * xm * s;
                q = 1.0 - s;
            } else {
                q = fa / fc;
                double r = fb / fc;
                p = s * (2.0 * xm * q * (q - r) - (b - a) * (r - 1.0));
                q = (q - 1.0) * (r - 1.0) * (s - 1.0);
            }
            if (p > 0.0) q = -q;
            p = std::abs(p);

            double min1 = 3.0 * xm * q - std::abs(tol1 * q);
            double min2 = std::abs(e * q);
            if (2.0 * p < std::min(min1, min2)) {
                e = d;
                d = p / q;
            } else {
                d = xm;
                e = d;
            }
        } else {
            d = xm;
            e = d;
        }

        a = b;
        fa = fb;
        if (std::abs(d) > tol1) {
            b += d;
        } else {
            b += (xm >= 0.0 ? tol1 : -tol1);
        }
        fb = f(b);
    }
    return b;
}

// =============================================================================
// 3. XFLR5 POLAR PARSER & MULTI-RE INTERPOLATOR
// =============================================================================
struct Polar {
    double Re = 0.0;
    std::vector<double> alpha;
    std::vector<double> cl;
    std::vector<double> cd;
    std::vector<double> cm;
    std::string file;
};

std::string to_lower_copy(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(),
                   [](unsigned char ch) { return static_cast<char>(std::tolower(ch)); });
    return s;
}

std::string trim_copy(const std::string& s) {
    size_t start = s.find_first_not_of(" \t\r\n");
    if (start == std::string::npos) return "";
    size_t end = s.find_last_not_of(" \t\r\n");
    return s.substr(start, end - start + 1);
}

std::vector<std::string> split_line(const std::string& line, bool is_csv) {
    std::vector<std::string> tokens;
    if (is_csv) {
        std::stringstream ss(line);
        std::string item;
        while (std::getline(ss, item, ',')) {
            std::string t = trim_copy(item);
            if (!t.empty()) tokens.push_back(t);
        }
    } else {
        std::istringstream iss(line);
        std::string item;
        while (iss >> item) {
            tokens.push_back(item);
        }
    }
    return tokens;
}

double parse_re_from_text_or_name(const std::string& header_text, const std::string& filepath) {
    std::smatch m;
    // Example XFLR5 header: "Re =   1.050 e 6" or "Re = 1.050e6"
    std::regex re_header(R"(Re\s*=\s*([0-9]+(?:\.[0-9]+)?)\s*[eE]\s*([+-]?[0-9]+))");
    if (std::regex_search(header_text, m, re_header)) {
        double mantissa = std::stod(m[1].str());
        int exp_val = std::stoi(m[2].str());
        return mantissa * std::pow(10.0, exp_val);
    }

    // Example filename: "vr7_T1_Re0.600_M0.25_N9.0.txt"
    std::string fname = fs::path(filepath).filename().string();
    std::regex re_fname(R"(Re([0-9]+(?:\.[0-9]+)?))");
    if (std::regex_search(fname, m, re_fname)) {
        double val = std::stod(m[1].str());
        return (val < 100.0) ? val * 1e6 : val;
    }

    throw std::runtime_error("Could not detect Reynolds number in " + filepath);
}

Polar load_xflr5_polar_file(const std::string& filepath) {
    std::ifstream ifs(filepath);
    if (!ifs.is_open()) {
        throw std::runtime_error("Failed to open file: " + filepath);
    }

    std::vector<std::string> lines;
    std::string line;
    while (std::getline(ifs, line)) {
        lines.push_back(line);
    }

    std::string full_header;
    for (size_t i = 0; i < std::min<size_t>(15, lines.size()); ++i) {
        full_header += lines[i] + "\n";
    }
    double re_val = parse_re_from_text_or_name(full_header, filepath);

    int header_idx = -1;
    bool is_csv = (to_lower_copy(fs::path(filepath).extension().string()) == ".csv");
    int idx_alpha = -1, idx_cl = -1, idx_cd = -1, idx_cm = -1;

    for (size_t i = 0; i < lines.size(); ++i) {
        std::string low = to_lower_copy(lines[i]);
        if (low.find("alpha") != std::string::npos &&
            low.find("cl") != std::string::npos &&
            low.find("cd") != std::string::npos) {
            header_idx = static_cast<int>(i);
            if (lines[i].find(',') != std::string::npos) is_csv = true;

            auto cols = split_line(low, is_csv);
            for (size_t c = 0; c < cols.size(); ++c) {
                if (cols[c] == "alpha" && idx_alpha < 0) idx_alpha = static_cast<int>(c);
                else if (cols[c] == "cl" && idx_cl < 0) idx_cl = static_cast<int>(c);
                else if (cols[c] == "cd" && idx_cd < 0) idx_cd = static_cast<int>(c);
                else if (cols[c] == "cm" && idx_cm < 0) idx_cm = static_cast<int>(c);
            }
            break;
        }
    }

    if (header_idx < 0 || idx_alpha < 0 || idx_cl < 0 || idx_cd < 0) {
        throw std::runtime_error("Could not find 'alpha CL CD' header in " + filepath);
    }

    struct RawRow { double alpha, cl, cd, cm; };
    std::vector<RawRow> raw_rows;

    for (size_t i = static_cast<size_t>(header_idx + 1); i < lines.size(); ++i) {
        std::string s = trim_copy(lines[i]);
        if (s.empty()) continue;
        if (s.find_first_not_of("-= ,") == std::string::npos) continue;

        auto parts = split_line(s, is_csv);
        int needed = std::max({idx_alpha, idx_cl, idx_cd, idx_cm});
        if (static_cast<int>(parts.size()) <= needed) continue;

        try {
            double a = std::stod(parts[idx_alpha]);
            double cl = std::stod(parts[idx_cl]);
            double cd = std::stod(parts[idx_cd]);
            double cm = (idx_cm >= 0) ? std::stod(parts[idx_cm]) : 0.0;
            raw_rows.push_back({a, cl, cd, cm});
        } catch (...) {
            continue;
        }
    }

    if (raw_rows.empty()) {
        throw std::runtime_error("No numeric polar rows found in " + filepath);
    }

    // Sort by alpha and remove duplicates
    std::sort(raw_rows.begin(), raw_rows.end(),
              [](const RawRow& lhs, const RawRow& rhs) { return lhs.alpha < rhs.alpha; });

    Polar p;
    p.Re = re_val;
    p.file = fs::path(filepath).filename().string();
    for (const auto& r : raw_rows) {
        if (!p.alpha.empty() && std::abs(r.alpha - p.alpha.back()) < 1e-9) continue;
        p.alpha.push_back(r.alpha);
        p.cl.push_back(r.cl);
        p.cd.push_back(r.cd);
        p.cm.push_back(r.cm);
    }
    return p;
}

class MultiRePolarTable {
public:
    std::vector<Polar> polars;
    std::vector<double> re_values;
    double cd_factor = 1.0;

    MultiRePolarTable(std::vector<Polar> polar_list, double cd_mult = 1.0)
        : polars(std::move(polar_list)), cd_factor(cd_mult) {
        std::sort(polars.begin(), polars.end(),
                  [](const Polar& a, const Polar& b) { return a.Re < b.Re; });
        re_values.reserve(polars.size());
        for (const auto& p : polars) re_values.push_back(p.Re);
    }

    static MultiRePolarTable from_directory(const std::string& polar_dir, double cd_mult = 1.0) {
        if (!fs::exists(polar_dir) || !fs::is_directory(polar_dir)) {
            throw std::runtime_error("Polar directory does not exist: " + polar_dir);
        }

        std::vector<std::string> files;
        for (const auto& entry : fs::directory_iterator(polar_dir)) {
            if (!entry.is_regular_file()) continue;
            std::string ext = to_lower_copy(entry.path().extension().string());
            if (ext == ".txt" || ext == ".csv") {
                files.push_back(entry.path().string());
            }
        }
        std::sort(files.begin(), files.end());

        if (files.empty()) {
            throw std::runtime_error("No .txt or .csv polar files found in '" + polar_dir + "'");
        }

        std::vector<Polar> loaded;
        for (const auto& fp : files) {
            try {
                loaded.push_back(load_xflr5_polar_file(fp));
            } catch (const std::exception& exc) {
                std::cerr << "[Warning] Skipping " << fs::path(fp).filename().string()
                          << ": " << exc.what() << "\n";
            }
        }

        if (loaded.empty()) {
            throw std::runtime_error("Failed to parse any valid XFLR5 polars in '" + polar_dir + "'");
        }
        return MultiRePolarTable(std::move(loaded), cd_mult);
    }

    static MultiRePolarTable vr7_demo(double cd_mult = 1.0) {
        std::vector<double> re_list = {3.0e5, 6.0e5, 9.0e5, 1.2e6, 1.5e6};
        std::vector<Polar> demo_polars;

        for (double re_val : re_list) {
            Polar p;
            p.Re = re_val;
            p.file = "demo_VR7";
            double re_scale = std::log10(re_val / 3.0e5) / std::log10(1.5e6 / 3.0e5);
            double cl_max = 1.38 + 0.20 * re_scale;
            double alpha_stall = 12.2 + 1.6 * re_scale;
            double cd_min = 0.0092 - 0.0026 * re_scale;

            for (int i = 0; i < 45; ++i) {
                double a = -4.0 + i * (22.0 / 44.0);
                double cl_lin = 0.108 * (a + 1.8);
                double stall_drop = (a > alpha_stall) ? 0.045 * std::pow(a - alpha_stall, 1.6) : 0.0;
                double cl = std::min(cl_lin, cl_max) - stall_drop;
                double cd_stall = (a > alpha_stall) ? 0.015 * std::pow(a - alpha_stall, 1.5) : 0.0;
                double cd = cd_min + 0.0055 * std::pow(cl - 0.65, 2) + cd_stall;
                double cm = -0.048 + 0.0012 * a - ((a > alpha_stall) ? 0.01 * (a - alpha_stall) : 0.0);

                p.alpha.push_back(a);
                p.cl.push_back(cl);
                p.cd.push_back(cd);
                p.cm.push_back(cm);
            }
            demo_polars.push_back(std::move(p));
        }
        return MultiRePolarTable(std::move(demo_polars), cd_mult);
    }

    std::tuple<double, double, double> lookup(double alpha_deg, double re_val) const {
        if (polars.size() == 1 || re_val <= re_values.front()) {
            return eval_single(polars.front(), alpha_deg);
        }
        if (re_val >= re_values.back()) {
            return eval_single(polars.back(), alpha_deg);
        }

        auto it = std::lower_bound(re_values.begin(), re_values.end(), re_val);
        size_t hi = static_cast<size_t>(std::distance(re_values.begin(), it));
        size_t lo = hi - 1;

        double w = (re_val - re_values[lo]) / (re_values[hi] - re_values[lo]);
        auto [cl0, cd0, cm0] = eval_single(polars[lo], alpha_deg);
        auto [cl1, cd1, cm1] = eval_single(polars[hi], alpha_deg);
        return {
            cl0 + w * (cl1 - cl0),
            cd0 + w * (cd1 - cd0),
            cm0 + w * (cm1 - cm0)
        };
    }

private:
    std::tuple<double, double, double> eval_single(const Polar& p, double alpha_deg) const {
        double cl = linear_interp(alpha_deg, p.alpha, p.cl);
        double cd = linear_interp(alpha_deg, p.alpha, p.cd) * cd_factor;
        double cm = linear_interp(alpha_deg, p.alpha, p.cm);
        return {cl, cd, cm};
    }
};

// =============================================================================
// 4. 3D HOVER BEMT SOLVER (PRANDTL TIP + ROOT LOSS)
// =============================================================================
struct StationResult {
    double r_m;
    double r_over_R;
    double chord_m;
    double Re;
    double F_prandtl;
    double theta_deg;
    double phi_deg;
    double alpha_deg;
    double v_i_m_s;
    double Cl;
    double Cd;
    double Cm;
    double Cl_over_Cd;
    double dT_dr_total_N_m;
    double dT_dr_1blade_N_m;
    double dQ_dr_total_Nm_m;
    double dM_pitch_1blade_Nm_m;
    double dr_m;
};

struct RotorSummary {
    double T_N;
    double T_lbf;
    double Q_Nm;
    double P_kW;
    double P_ideal_kW;
    double FM;
    double C_T;
    double C_Q;
    double C_P;
    double solidity;
    double RPM;
    double V_tip_m_s;
    double M_tip;
    double alpha_design_deg;
    double washout_deg;
    double root_bending_1blade_Nm;
    double pitch_moment_1blade_Nm;
};

double prandtl_loss_factor(double x, double x_root, int N_blades, double phi_rad) {
    double sin_phi = std::max(std::abs(std::sin(phi_rad)), 1e-4);

    double f_tip = 0.5 * N_blades * (1.0 - x) / (x * sin_phi);
    double F_tip = (2.0 / PI) * std::acos(std::clamp(std::exp(-f_tip), 0.0, 1.0));

    double f_root = 0.5 * N_blades * (x - x_root) / (x * sin_phi);
    double F_root = (2.0 / PI) * std::acos(std::clamp(std::exp(-f_root), 0.0, 1.0));

    return std::max(F_tip * F_root, 1e-3);
}

std::pair<RotorSummary, std::vector<StationResult>>
solve_hover_bemt_design_alpha(const Config& cfg, const MultiRePolarTable& polar_table,
                              double alpha_target_deg) {
    const double rho = cfg.rho;
    const double mu = cfg.mu;
    const double R = cfg.R;
    const int N_b = cfg.N_blades;
    const double c = cfg.chord;
    const double V_tip = cfg.V_tip;
    const double omega = V_tip / R;
    const double x_root = cfg.r_root_frac;
    const double sigma_local = (N_b * c) / (PI * R);

    const double dx = (1.0 - x_root) / cfg.n_stations;
    const double dr = dx * R;

    std::vector<StationResult> stations;
    stations.reserve(cfg.n_stations);

    double T_total = 0.0;
    double Q_total = 0.0;
    double root_bending_1b = 0.0;
    double pitch_moment_1b = 0.0;

    for (int i = 0; i < cfg.n_stations; ++i) {
        double x = x_root + (i + 0.5) * dx;
        double r = x * R;
        double V_tan = omega * r;
        double Re_local = rho * V_tan * c / mu;

        auto [cl, cd, cm] = polar_table.lookup(alpha_target_deg, Re_local);

        auto residual = [&](double phi) -> double {
            double F = prandtl_loss_factor(x, x_root, N_b, phi);
            double cos_p = std::cos(phi);
            double sin_p = std::sin(phi);
            double tan_p = sin_p / cos_p;
            double lhs = (sigma_local / (8.0 * x)) * (cl * cos_p - cd * sin_p) / (cos_p * cos_p);
            double rhs = F * (tan_p * tan_p);
            return lhs - rhs;
        };

        double phi_rad = brentq(residual, 1e-4, deg_to_rad(55.0), 1e-7);
        double F_val = prandtl_loss_factor(x, x_root, N_b, phi_rad);

        double phi_deg = rad_to_deg(phi_rad);
        double theta_deg = alpha_target_deg + phi_deg;

        double v_i = V_tan * std::tan(phi_rad);
        double V_res = std::hypot(V_tan, v_i);
        double q_dyn = 0.5 * rho * V_res * V_res;

        double dL_dr_1b = q_dyn * c * cl;
        double dD_dr_1b = q_dyn * c * cd;
        double dT_dr_1b = dL_dr_1b * std::cos(phi_rad) - dD_dr_1b * std::sin(phi_rad);
        double dQ_dr_1b = (dL_dr_1b * std::sin(phi_rad) + dD_dr_1b * std::cos(phi_rad)) * r;
        double dM_pitch_dr_1b = q_dyn * (c * c) * cm;

        double dT_dr_tot = N_b * dT_dr_1b;
        double dQ_dr_tot = N_b * dQ_dr_1b;

        T_total += dT_dr_tot * dr;
        Q_total += dQ_dr_tot * dr;
        root_bending_1b += dT_dr_1b * r * dr;
        pitch_moment_1b += dM_pitch_dr_1b * dr;

        stations.push_back({
            r, x, c, Re_local, F_val, theta_deg, phi_deg, alpha_target_deg,
            v_i, cl, cd, cm, cl / std::max(cd, 1e-6),
            dT_dr_tot, dT_dr_1b, dQ_dr_tot, dM_pitch_dr_1b, dr
        });
    }

    double P_total = Q_total * omega;
    double A_disk = PI * R * R;
    double C_T = T_total / (rho * A_disk * V_tip * V_tip);
    double C_Q = Q_total / (rho * A_disk * R * V_tip * V_tip);
    double C_P = P_total / (rho * A_disk * V_tip * V_tip * V_tip);
    double P_ideal = std::pow(T_total, 1.5) / std::sqrt(2.0 * rho * A_disk);
    double FM = (P_total > 0.0) ? (P_ideal / P_total) : 0.0;

    RotorSummary summary {
        T_total,
        T_total / 4.4482216,
        Q_total,
        P_total / 1000.0,
        P_ideal / 1000.0,
        FM,
        C_T,
        C_Q,
        C_P,
        sigma_local,
        omega * 60.0 / (2.0 * PI),
        V_tip,
        V_tip / cfg.a_sound,
        alpha_target_deg,
        stations.back().theta_deg - stations.front().theta_deg,
        root_bending_1b,
        pitch_moment_1b
    };

    return {summary, stations};
}

std::pair<RotorSummary, std::vector<StationResult>>
trim_to_target_thrust(const Config& cfg, const MultiRePolarTable& polar_table) {
    auto thrust_err = [&](double alpha_deg) -> double {
        auto [s, _] = solve_hover_bemt_design_alpha(cfg, polar_table, alpha_deg);
        return s.T_N - cfg.T_target;
    };

    double alpha_trim = brentq(thrust_err, 0.5, 11.5, 1e-4);
    return solve_hover_bemt_design_alpha(cfg, polar_table, alpha_trim);
}

// =============================================================================
// 5. CSV EXPORT & CLI ENTRYPOINT
// =============================================================================
void write_csv(const std::string& filename, const std::vector<StationResult>& stations) {
    std::ofstream ofs(filename);
    if (!ofs.is_open()) {
        throw std::runtime_error("Failed to open output CSV for writing: " + filename);
    }

    ofs << "r_m,r_over_R,chord_m,Re,F_prandtl,theta_deg,phi_deg,alpha_deg,v_i_m_s,"
           "Cl,Cd,Cm,Cl_over_Cd,dT_dr_total_N_m,dT_dr_1blade_N_m,dQ_dr_total_Nm_m,"
           "dM_pitch_1blade_Nm_m,dr_m\n";

    ofs << std::setprecision(10);
    for (const auto& s : stations) {
        ofs << s.r_m << "," << s.r_over_R << "," << s.chord_m << "," << s.Re << ","
            << s.F_prandtl << "," << s.theta_deg << "," << s.phi_deg << "," << s.alpha_deg << ","
            << s.v_i_m_s << "," << s.Cl << "," << s.Cd << "," << s.Cm << ","
            << s.Cl_over_Cd << "," << s.dT_dr_total_N_m << "," << s.dT_dr_1blade_N_m << ","
            << s.dQ_dr_total_Nm_m << "," << s.dM_pitch_1blade_Nm_m << "," << s.dr_m << "\n";
    }
}

int main(int argc, char* argv[]) {
    try {
        Config cfg;
        std::string polar_dir;
        std::string out_csv = "bemt_blade_schedule.csv";
        bool use_demo = false;
        bool do_trim = true;

        for (int i = 1; i < argc; ++i) {
            std::string arg = argv[i];
            if (arg == "--polar-dir" && i + 1 < argc) {
                polar_dir = argv[++i];
            } else if (arg == "--out-csv" && i + 1 < argc) {
                out_csv = argv[++i];
            } else if (arg == "--demo") {
                use_demo = true;
            } else if (arg == "--trim") {
                do_trim = true;
            } else if (arg == "--no-trim") {
                do_trim = false;
            } else if (arg == "--help" || arg == "-h") {
                std::cout << "Usage: " << argv[0]
                          << " [--polar-dir <dir>] [--demo] [--trim | --no-trim] [--out-csv <file>]\n";
                return 0;
            }
        }

        std::string source_label;
        MultiRePolarTable polar_table = [&]() {
            if (!polar_dir.empty()) {
                auto tbl = MultiRePolarTable::from_directory(polar_dir, cfg.cd_roughness_factor);
                source_label = std::to_string(tbl.polars.size()) + " XFLR5 polars from '" + polar_dir + "'";
                return tbl;
            }
            if (!use_demo) {
                std::cout << "[Info] No --polar-dir supplied; running with built-in VR-7 demo polars.\n";
            }
            source_label = "Built-in VR-7 demo polars (Re 0.30M - 1.50M)";
            return MultiRePolarTable::vr7_demo(cfg.cd_roughness_factor);
        }();

        auto [summary, stations] = do_trim
            ? trim_to_target_thrust(cfg, polar_table)
            : solve_hover_bemt_design_alpha(cfg, polar_table, cfg.alpha_design_deg);

        std::cout << "\n" << std::string(68, '=') << "\n"
                  << "  3D HOVER BEMT RESULTS (PRANDTL TIP + ROOT LOSS) [C++17]\n"
                  << std::string(68, '=') << "\n"
                  << std::fixed
                  << "  Polar Source       : " << source_label << "\n"
                  << "  Rotor Geometry     : " << cfg.N_blades << " blades | R = "
                  << std::setprecision(2) << cfg.R << " m | c = "
                  << std::setprecision(1) << cfg.chord * 100.0 << " cm | sigma = "
                  << std::setprecision(4) << summary.solidity << "\n"
                  << "  Speed              : V_tip = " << std::setprecision(1) << summary.V_tip_m_s
                  << " m/s | RPM = " << summary.RPM << " | M_tip = "
                  << std::setprecision(3) << summary.M_tip << "\n"
                  << std::string(68, '-') << "\n"
                  << "  Total Thrust (T)   : " << std::setprecision(2) << summary.T_N
                  << " N  (" << std::setprecision(1) << summary.T_lbf << " lbf)\n"
                  << "  Shaft Torque (Q)   : " << std::setprecision(2) << summary.Q_Nm << " N*m\n"
                  << "  Hover Power (P)    : " << std::setprecision(2) << summary.P_kW
                  << " kW  (Ideal: " << summary.P_ideal_kW << " kW)\n"
                  << "  Figure of Merit    : " << std::setprecision(3) << summary.FM << "\n"
                  << "  Coefficients       : C_T = " << std::setprecision(6) << summary.C_T
                  << " | C_Q = C_P = " << summary.C_Q << "\n"
                  << std::string(68, '-') << "\n"
                  << "  Design AoA (alpha) : " << std::setprecision(2) << summary.alpha_design_deg << " deg\n"
                  << "  Total Blade Washout: " << std::setprecision(2) << summary.washout_deg << " deg (root to tip)\n"
                  << "  Root Flap Moment   : " << std::setprecision(1) << summary.root_bending_1blade_Nm
                  << " N*m (per blade, aerodynamic)\n"
                  << "  Total Pitch Moment : " << std::setprecision(2) << summary.pitch_moment_1blade_Nm
                  << " N*m (per blade, nose-down)\n"
                  << std::string(68, '=') << "\n\n";

        std::cout << "Sample Blade Twist & Load Schedule (for CAD / FEA):\n"
                  << std::setw(8) << "r_m" << std::setw(10) << "r_over_R"
                  << std::setw(10) << "Re" << std::setw(11) << "theta_deg"
                  << std::setw(9) << "phi_deg" << std::setw(9) << "Cl"
                  << std::setw(9) << "Cd" << std::setw(18) << "dT_dr_1blade_N_m" << "\n";

        const int n_samples = 8;
        for (int k = 0; k < n_samples; ++k) {
            size_t idx = static_cast<size_t>(
                std::round(k * (stations.size() - 1.0) / (n_samples - 1.0)));
            const auto& s = stations[idx];
            std::cout << std::fixed
                      << std::setw(8) << std::setprecision(3) << s.r_m
                      << std::setw(10) << std::setprecision(3) << s.r_over_R
                      << std::setw(10) << std::setprecision(0) << s.Re
                      << std::setw(11) << std::setprecision(3) << s.theta_deg
                      << std::setw(9) << std::setprecision(3) << s.phi_deg
                      << std::setw(9) << std::setprecision(3) << s.Cl
                      << std::setw(9) << std::setprecision(3) << s.Cd
                      << std::setw(18) << std::setprecision(3) << s.dT_dr_1blade_N_m << "\n";
        }

        write_csv(out_csv, stations);
        std::cout << "\nExported full " << stations.size()
                  << "-station schedule to: " << out_csv << "\n";
        return 0;
    } catch (const std::exception& exc) {
        std::cerr << "[Error] " << exc.what() << "\n";
        return 1;
    }
}
