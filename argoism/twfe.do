version 18
set more off
import delimited "../input.csv", clear varnames(1) case(preserve) asdouble encoding("utf-8")
isid year code
local x ln数字化转型 size lage cflow qycs dual employ bods idr MARKET
foreach v in TFP_LP `x' {
    drop if missing(`v')
}
file open out using report.txt, write text
file write out "complete " (_N) _n
while 1 {
    gen byte prune = 0
    foreach k in code year {
        bysort `k': replace prune = 1 if _N == 1
    }
    quietly count if prune
    if r(N)==0 continue, break
    file write out "round " (r(N)) _n
    drop if prune
    drop prune
}
xtset code year
levelsof year, local(times)
xtreg TFP_LP `x' i.year, fe vce(cluster code)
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
sort code year
export delimited code year if chosen using keys.csv, replace
display "ARGOISM_TWFE_COMPLETE"
