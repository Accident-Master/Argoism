version 18
set more off
import delimited "../input.csv", clear varnames(1) case(preserve) asdouble encoding("utf-8")
if _N > 0 {
    isid _argo_year _argo_id
}
local x _argo_x _argo_c1 _argo_c2 _argo_c3 _argo_c4 _argo_c5 _argo_c6 _argo_c7 _argo_c8 _argo_c9
foreach v in _argo_y `x' {
    capture confirm numeric variable `v'
    if _rc != 0 {
        destring `v', replace
    }
    drop if missing(`v')
}
file open out using report.txt, write text replace
file write out "complete " (_N) _n
while _N > 0 {
    gen byte prune = 0
    foreach k in _argo_id _argo_year {
        bysort `k': replace prune = 1 if _N == 1
    }
    quietly count if prune
    if r(N) == 0 {
        drop prune
        continue, break
    }
    file write out "round " (r(N)) _n
    drop if prune
    drop prune
}
if _N == 0 {
    file write out "diagnostic empty" _n
    file close out
    preserve
    clear
    set obs 0
    gen long _argo_id = .
    gen long _argo_year = .
    export delimited _argo_id _argo_year using keys.csv, replace
    restore
    display "ARGOISM_TWFE_EMPTY"
    exit
}
xtset _argo_id _argo_year
levelsof _argo_year, local(times)
capture noisily xtreg _argo_y `x' i._argo_year, fe vce(cluster _argo_id)
local rc = _rc
if `rc' != 0 {
    file write out "diagnostic stata_error " (`rc') _n
    file close out
    display "ARGOISM_TWFE_ERR " (`rc')
    exit `rc'
}
file write out "diagnostic ok" _n
file write out "model " (e(N)) " " (e(N_clust)) " " (e(rank)) " " (e(df_r)) " " (e(df_m)) " `e(model)' `e(clustvar)'" _n
file write out "years `times'" _n
scalar z95 = invttail(e(df_r), 0.025)
foreach v in `x' {
    scalar beta = _b[`v']
    scalar err = _se[`v']
    file write out "`v' " %25.17g (beta) " " %25.17g (err) " " %25.17g (2*ttail(e(df_r),abs(beta/err))) " " %25.17g (beta-z95*err) " " %25.17g (beta+z95*err) _n
}
file close out
generate byte chosen = e(sample)
sort _argo_id _argo_year
export delimited _argo_id _argo_year if chosen using keys.csv, replace
display "ARGOISM_TWFE_COMPLETE"
