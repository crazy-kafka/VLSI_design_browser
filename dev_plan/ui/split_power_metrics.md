Plan / as-built: [split_power_metrics_plan.md](split_power_metrics_plan.md)

# Add more power metrics
total = dynamic + leakage
comb dyn = dynamic power of combinational cell which is not clock cell
seq dyn = dynamic power of register cell which is not clock cell
clock dyn = dynamic power of clock cell
macro dyn = dynamic power of macro
comb lk = leakage power of combinational cell which is not clock cell
seq lk = leakage power of register cell which is not clock cell
clock lk = leakage power of clock cell
macro lk = leakage power of macro
dyn ratio = dynamic power ratio
lk ratio = leakage power ratio
total ratio = total power ratio

Now the power metrics will be Dynamic, Leakage, Total, comb dyn, seq dyn, clock dyn, macro dyn, B/I dyn, comb lk, seq lk, clock lk, clock lk, macro lk, dyn ratio, lk ratio, total ratio

# Split power metrics from current total metrics, the rest will be called common metrics
Since power metrics number increase a lot, it is not suitable to display those with common metrics together. Add a button to switch hierarchy tree metrics between common metrics and power metrics.

# Create a doc to record all metrics' information for what does it mean and how it is computed. Also give a guide in doc for other developer to add custom metrics

