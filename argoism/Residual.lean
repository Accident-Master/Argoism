import Std

namespace Residual
abbrev Sample := List (Int × Int)
def xx (s : Sample) := (s.map (fun z => z.1*z.1)).sum
def xy (s : Sample) := (s.map (fun z => z.1*z.2)).sum
-- q² RSS(p/q) on common-denominator integer coordinates
def loss (s : Sample) (p q : Int) :=
  (s.map (fun z => (q*z.2-p*z.1)*(q*z.2-p*z.1))).sum

theorem expansion (s : Sample) (a b p q : Int) :
    a*a*loss s p q - q*q*loss s b a =
      (a*p-q*b)*(a*p+q*b)*xx s - (a*p-q*b)*(a*q+a*q)*xy s := by
  induction s with
  | nil => simp [loss,xx,xy]
  | cons z zs ih =>
    simp only [loss,xx,xy,List.map_cons,List.sum_cons] at *
    simp only [Int.mul_add,Int.add_mul] at *
    simp only [Int.mul_sub,Int.sub_mul,Int.mul_add,Int.add_mul,
               Int.mul_assoc,Int.mul_left_comm,Int.mul_comm] at *
    omega

theorem identity (s : Sample) (p q : Int) :
    xx s*xx s*loss s p q - q*q*loss s (xy s) (xx s) =
      (xx s*p-q*xy s)*(xx s*p-q*xy s)*xx s := by
  rw [expansion]
  simp only [Int.mul_sub,Int.sub_mul,Int.mul_add,Int.add_mul,
             Int.mul_assoc,Int.mul_left_comm,Int.mul_comm]
  omega

theorem uniqueSlope (s : Sample) (h : 0 < xx s) (p q : Int) (_hq : 0 < q) :
    q*q*loss s (xy s) (xx s) ≤ xx s*xx s*loss s p q ∧
    (q*q*loss s (xy s) (xx s) = xx s*xx s*loss s p q ↔ xx s*p = q*xy s) := by
  have e := identity s p q
  by_cases he : xx s*p = q*xy s
  · rw [he, Int.sub_self, Int.zero_mul, Int.zero_mul] at e
    omega
  · let t := xx s*p-q*xy s
    have pos : 0 < t*t := by
      by_cases ht : 0 < t
      · exact Int.mul_pos ht ht
      · have hn : 0 < -t := by unfold t at *; omega
        have := Int.mul_pos hn hn
        rwa [Int.neg_mul_neg] at this
    have hp := Int.mul_pos pos h
    unfold t at hp
    omega
#print axioms uniqueSlope
end Residual
