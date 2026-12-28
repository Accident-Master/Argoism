version 18
clear all
set more off

* Independent Stata 18 reference estimator for SPEC-01/TFP_LP-PILOT.
* Reads ONLY the raw authorized 13-column original-header CSV (zero _argo_* headers, zero pre-filtering).
* Adapted from reference-v3-original.do to preserve literal code keys (including leading zeros) & strict diagnostics.

import delimited using "../input.csv", varnames(1) encoding("utf-8") case(preserve) asdouble stringcols(1) clear

file open ref using "report.txt", write text replace
if _N == 0 {
    file write ref "complete 0" _n
    file write ref "diagnostic empty" _n
    file close ref
    preserve
    clear
    set obs 0
    gen str1 code = ""
    gen long year = .
    export delimited code year using "keys.csv", replace
    restore
    display "ARGOISM_R5_REF_EMPTY"
    exit
}

capture assert code == strtrim(code)
if _rc != 0 {
    file write ref "complete 0" _n
    file write ref "diagnostic stata_error 459" _n
    file close ref
    display "ARGOISM_R5_REF_ERR 459"
    exit 459
}
capture assert code != "" & !missing(year)
if _rc != 0 {
    file write ref "complete 0" _n
    file write ref "diagnostic stata_error 459" _n
    file close ref
    display "ARGOISM_R5_REF_ERR 459"
    exit 459
}
capture confirm numeric variable year
if _rc != 0 {
    capture destring year, replace
    if _rc != 0 {
        file write ref "complete 0" _n
        file write ref "diagnostic stata_error 109" _n
        file close ref
        display "ARGOISM_R5_REF_ERR 109"
        exit 109
    }
}
capture assert year == floor(year)
if _rc != 0 {
    file write ref "complete 0" _n
    file write ref "diagnostic stata_error 198" _n
    file close ref
    display "ARGOISM_R5_REF_ERR 198"
    exit 198
}
capture isid code year
if _rc != 0 {
    local rc = _rc
    file write ref "complete 0" _n
    file write ref "diagnostic stata_error " (`rc') _n
    file close ref
    display "ARGOISM_R5_REF_ERR " (`rc')
    exit `rc'
}

local cols ln数字化转型 size lage cflow qycs dual employ bods idr MARKET
foreach z in TFP_LP `cols' {
    capture confirm numeric variable `z'
    if _rc != 0 {
        capture destring `z', replace
        if _rc != 0 {
            file write ref "complete 0" _n
            file write ref "diagnostic stata_error 109" _n
            file close ref
            display "ARGOISM_R5_REF_ERR 109"
            exit 109
        }
    }
}

egen incomplete = rowmiss(TFP_LP `cols')
drop if incomplete
drop incomplete
file write ref "complete " (_N) _n

while _N > 0 {
    bysort year: gen long bytime = _N
    bysort code: gen long byfirm = _N
    quietly count if bytime == 1 | byfirm == 1
    local changed = r(N)
    if `changed' == 0 {
        drop bytime byfirm
        continue, break
    }
    file write ref "round " (`changed') _n
    keep if bytime > 1 & byfirm > 1
    drop bytime byfirm
}

if _N == 0 {
    file write ref "diagnostic empty" _n
    file close ref
    preserve
    clear
    set obs 0
    gen str1 code = ""
    gen long year = .
    export delimited code year using "keys.csv", replace
    restore
    display "ARGOISM_R5_REF_EMPTY"
    exit
}

egen long _ref_id = group(code)
xtset _ref_id year
levelsof year, local(yrs)
capture noisily xtreg TFP_LP `cols' ib(first).year, fe vce(cluster _ref_id)
local rc = _rc
if `rc' != 0 {
    file write ref "diagnostic stata_error " (`rc') _n
    file close ref
    display "ARGOISM_R5_REF_ERR " (`rc')
    exit `rc'
}
if "`e(model)'" != "fe" | "`e(clustvar)'" != "_ref_id" {
    file write ref "diagnostic stata_error 198" _n
    file close ref
    display "ARGOISM_R5_REF_ERR 198"
    exit 198
}

file write ref "diagnostic ok" _n
file write ref "model " (e(N)) " " (e(N_clust)) " " (e(rank)) " " (e(df_r)) " " (e(df_m)) " `e(model)' code" _n
file write ref "years `yrs'" _n
scalar tcrit = invttail(e(df_r), 0.025)
foreach z of local cols {
    scalar bval = _b[`z']
    scalar sval = _se[`z']
    file write ref "`z' " %25.17g (bval) " " %25.17g (sval) " " %25.17g (2*ttail(e(df_r), abs(bval/sval))) " " %25.17g (bval - tcrit*sval) " " %25.17g (bval + tcrit*sval) _n
}
file close ref

keep if e(sample)
keep code year
sort code year
export delimited code year using "keys.csv", replace
display "ARGOISM_R5_REF_COMPLETE"
