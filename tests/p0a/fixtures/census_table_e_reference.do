version 16
clear all
set more off
import delimited using panel.csv, varnames(1) stringcols(1) asdouble
egen region = group(area_id)
regress resident_population post2020, vce(cluster region)
generate byte used = e(sample)
file open reference using reference.txt, write text
file write reference %15.0f (e(N)) _n %15.0f (e(N_clust)) _n
file write reference %24.17g (_b[_cons]) _n %24.17g (_se[_cons]) _n
file write reference %24.17g (_b[post2020]) _n %24.17g (_se[post2020]) _n
file close reference
export delimited area_id year if used using keys.csv, replace
