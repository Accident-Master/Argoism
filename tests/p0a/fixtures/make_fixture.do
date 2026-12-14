version 18
clear all
set more off
log using "fixture-safe.log", text replace
display "M0_STATA_VERSION " c(stata_version) " " c(MP)
set obs 28
generate int id = 29 - _n
generate double reading = .
replace reading = 0 in 28
local row = 1
foreach mark in a b c d e f g h i j k l m n o p q r s t u v w x y z {
    replace reading = .`mark' in `row'
    local ++row
}
generate double day = td(01jan2020) + id - 1
format day %td
generate double clock_ms = tc(01jan2020 00:00:00) + (id - 1) * 1000
format clock_ms %tc
generate float single = id / 10
generate double wide = id / 10
generate strL long_text = ustrunescape("\u865a\u6784\u57ce\u5e02") * 750
label variable reading "地区生产总值"
label define reading_label 0 "真实零值" .a "未采集" .z "不适用"
label values reading reading_label
label data "确定性虚构样本"
sort id
assert reading[1] == 0 & reading[2] == . & reading[3] == .z & reading[28] == .a
assert ustrlen(long_text) == 3000
save "original.dta", replace
datasignature
local signature = r(datasignature)
save "stata-resaved.dta", replace
clear
use "stata-resaved.dta"
cf _all using "original.dta"
datasignature
assert r(datasignature) == `"`signature'"'
display "M0_STATA_FIXTURE_AND_NATIVE_SAVE_REOPEN_OK"
log close
exit, clear

