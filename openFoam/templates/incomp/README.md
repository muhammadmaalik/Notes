# Steady laminar channel

Solver: `simpleFoam` (SIMPLE), with `simulationType laminar`. A 1 × 0.1 × 0.1 m
3D square duct, 40 × 8 × 8 cells. Inlet velocity is 0.01 m/s along +x,
`nu=1e-5 m²/s`, and Reynolds number based on hydraulic diameter is 100.

`0/U` sets the inlet and no-slip walls. The outlet uses
`pressureInletOutletVelocity`. `0/p` sets zero kinematic gauge pressure at
the outlet and zero-gradient conditions elsewhere. Pressure units are
m²/s²; multiply pressure differences by density to obtain Pa.

Edit velocity, viscosity, block dimensions/cell counts, and iteration limit
to suit your problem. Steady `endTime=500` is an iteration limit; `deltaT=1`
is not a physical transient step. Residual controls can stop the solve early.
Inspect residuals and mass balance. Do not use a laminar model for a turbulent
case without revisiting the model and its required fields.

From project root: `./scripts/foam run NAME`.



#Incompressible Fluids

A flow is said to be incompressible if the density of the fluid remains constant.
It is a property of the flow not of the fluid. 

In an incompressible flow, the divergence of the velocity field is zero, the density field does'nt
need to be uniform in an incompressible flow. But the density of the fluid element should not change
as it moves through time and space. 

Compressible flow can, with good accuracy, be approximated as incompressible for steady flow,
only if the Mach number is less than 0.3.


#Governing Equations 

\text{The Navier-Stokes equations for incompressible flow are}

\begin{itemize}
    \item \text{Continuity equation}
    $$ \frac{\partial u_j}{\partial x_j} = 0 $$

    \item \text{Momentum equation}
    $$ \frac{\partial u_i}{\partial t} + u_j \frac{\partial u_i}{\partial x_j} + \frac{1}{\rho} \frac{\partial p}{\partial x_i} = \nu \Delta u_i $$

    \item \text{Energy equation}
    $$ \frac{\partial E}{\partial t} + u_j \frac{\partial E}{\partial x_j} = \Phi + \frac{1}{\rho} \frac{\partial}{\partial x_j} \left( k \frac{\partial T}{\partial x_j} \right) $$
\end{itemize}

These equations describe how an incompressible fluid moves and transfers heat. Written in \textbf{Einstein index notation}, a repeated index ($j$) in a single term means you sum over all three spatial directions ($x_1, x_2, x_3$).

\section*{1. Continuity Equation (Conservation of Mass)}
\begin{equation}
    \frac{\partial u_j}{\partial x_j} = 0
\end{equation}

\begin{itemize}
    \item \textbf{Variables:}
    \begin{itemize}
        \item $u_j$: Fluid velocity vector components ($u_1, u_2, u_3$ for the $x, y, z$ directions).
        \item $x_j$: Spatial coordinates ($x_1, x_2, x_3$).
    \end{itemize}
    \item \textbf{Term Breakdown:}
    \begin{itemize}
        \item $\frac{\partial u_j}{\partial x_j}$ (\textbf{Divergence of velocity}): Expands to $\frac{\partial u_1}{\partial x_1} + \frac{\partial u_2}{\partial x_2} + \frac{\partial u_3}{\partial x_3}$. Setting this to $0$ means the fluid cannot be compressed or expanded---whatever mass flows into a tiny volume must flow right back out.
    \end{itemize}
\end{itemize}

\section*{2. Momentum Equation (Newton's Second Law)}
\begin{equation}
    \frac{\partial u_i}{\partial t} + u_j \frac{\partial u_i}{\partial x_j} + \frac{1}{\rho} \frac{\partial p}{\partial x_i} = \nu \Delta u_i
\end{equation}

\begin{itemize}
    \item \textbf{Variables:}
    \begin{itemize}
        \item $t$: Time.
        \item $\rho$: Fluid density (constant for incompressible flow).
        \item $p$: Fluid pressure.
        \item $\nu$: Kinematic viscosity (fluid's internal resistance to flow, $\nu = \mu/\rho$).
        \item $\Delta$: The Laplacian operator $\left(\frac{\partial^2}{\partial x_1^2} + \frac{\partial^2}{\partial x_2^2} + \frac{\partial^2}{\partial x_3^2}\right)$.
    \end{itemize}
    \item \textbf{Term Breakdown:}
    \begin{itemize}
        \item $\frac{\partial u_i}{\partial t}$ (\textbf{Local acceleration}): How fast the velocity changes at a fixed point over time.
        \item $u_j \frac{\partial u_i}{\partial x_j}$ (\textbf{Convective acceleration}): How velocity changes because the fluid particle moves to a new location with a different speed.
        \item $\frac{1}{\rho} \frac{\partial p}{\partial x_i}$ (\textbf{Pressure gradient}): Fluids naturally accelerate from high-pressure areas to low-pressure areas.
        \item $\nu \Delta u_i$ (\textbf{Viscous diffusion}): Friction within the fluid that resists motion and smooths out sharp differences in velocity.
    \end{itemize}
\end{itemize}

\section*{3. Energy Equation (Conservation of Energy)}
\begin{equation}
    \frac{\partial E}{\partial t} + u_j \frac{\partial E}{\partial x_j} = \Phi + \frac{1}{\rho} \frac{\partial}{\partial x_j} \left( k \frac{\partial T}{\partial x_j} \right)
\end{equation}

\begin{itemize}
    \item \textbf{Variables:}
    \begin{itemize}
        \item $E$: Specific internal/thermal energy (energy per unit mass).
        \item $\Phi$: Viscous dissipation function.
        \item $k$: Thermal conductivity of the fluid.
        \item $T$: Temperature.
    \end{itemize}
    \item \textbf{Term Breakdown:}
    \begin{itemize}
        \item $\frac{\partial E}{\partial t}$ (\textbf{Local energy change}): How fast the thermal energy changes at a fixed point over time.
        \item $u_j \frac{\partial E}{\partial x_j}$ (\textbf{Convective energy transport}): Heat carried along physically by the moving fluid.
        \item $\Phi$ (\textbf{Viscous dissipation}): Mechanical energy turned into heat due to fluid friction.
        \item $\frac{1}{\rho} \frac{\partial}{\partial x_j} \left( k \frac{\partial T}{\partial x_j} \right)$ (\textbf{Thermal conduction}): Heat spreading naturally from hotter regions to cooler regions.
    \end{itemize}
\end{itemize}
