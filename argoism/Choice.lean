import Std

-- AF-01: two strictly positive price vectors (1,2), (2,1), income 2,
-- purchases (2,0), (0,2). The increasing concave linear utility x+y
-- rationalizes both budgets on the nonnegative integer lattice.
theorem AF01 (x y : Nat) :
    (x + 2*y ≤ 2 → x+y ≤ 2) ∧ (2*x+y ≤ 2 → x+y ≤ 2) ∧
    (1*2 + 2*0 = 2) ∧ (2*0 + 1*2 = 2) := by omega

-- AF-02: weak/strict arcs over a finite menu admit an integer
-- representation iff the number of strict steps in walks is bounded.
inductive Walk {A : Type} (edge : A → A → Nat → Prop) : A → A → Nat → Prop
  | refl (x) : Walk edge x x 0
  | step {x y z i j} : edge x y i → Walk edge y z j → Walk edge x z (i+j)

theorem AF02 {A : Type} (edge : A → A → Nat → Prop) (N : Nat) :
    (∃ u : A → Nat, (∀ a, u a ≤ N) ∧ ∀ a b i, edge a b i → u b + i ≤ u a) ↔
    (∀ a b i, Walk edge a b i → i ≤ N) := by
  constructor
  · rintro ⟨u,lim,h⟩ a b i path
    have aux : ∀ x y j, Walk edge x y j → u y + j ≤ u x := by
      intro x y j p
      induction p with
      | refl => omega
      | step e _ ih => have := h _ _ _ e; omega
    have := aux a b i path
    have := lim a
    omega
  · intro lim
    have mx : ∀ x : A, ∀ n : Nat, ∃ m, (∃ y, Walk edge x y m) ∧
        ∀ y j, Walk edge x y j → j ≤ n → j ≤ m := by
      intro x n
      induction n with
      | zero => exact ⟨0, ⟨x, .refl x⟩, fun _ _ _ h => h⟩
      | succ n ih =>
        by_cases top : ∃ y, Walk edge x y (n+1)
        · exact ⟨n+1, top, fun _ _ _ h => h⟩
        obtain ⟨m,p,k⟩ := ih
        refine ⟨m,p,?_⟩
        intro y j w hj
        have ne : j ≠ n+1 := by intro eq; subst j; exact top ⟨y,w⟩
        exact k y j w (by omega)
    let u := fun x => Classical.choose (mx x N)
    have spec (x) := Classical.choose_spec (mx x N)
    refine ⟨u, ?_, ?_⟩
    · intro x
      obtain ⟨y,w⟩ := (spec x).1
      exact lim x y _ w
    · intro a b i e
      obtain ⟨y,w⟩ := (spec b).1
      rw [Nat.add_comm]
      exact (spec a).2 y _ (.step e w) (lim _ _ _ (.step e w))

-- AF-03: integer after clearing denominators. Coordinates may be signed.
def score (xs : List (Int × Int × Int)) (f : Int → Int → Int) : Int :=
  (xs.map fun (w,a,b) => w * f a b).sum

theorem centered (xs : List (Int × Int × Int)) :
    score xs (fun a b => a-b) = score xs (fun a _ => a) - score xs (fun _ b => b) := by
  induction xs with
  | nil => simp [score]
  | cons x xs ih =>
    rcases x with ⟨w,a,b⟩
    simp only [score, List.map_cons, List.sum_cons, Int.mul_sub] at *
    omega

theorem AF03 {A : Type} (pair : A → List (Int × Int × Int)) (menu : A → Prop) (error : Int) :
    (∀ a, menu a → score (pair a) (fun x _ => x) + error ≥ score (pair a) (fun _ y => y)) ↔
    (∀ a, menu a → score (pair a) (fun x y => x-y) ≥ -error) := by
  simp only [centered]
  constructor <;> intro h a m <;> have := h a m <;> omega

theorem AF04 {W : Type} (prior extra : W → Prop) (w : W) :
    prior w ∧ extra w → prior w := fun h => h.1

theorem AF05 {W : Type} (ok : W → Prop) (diff : W → Int) (lo : Int)
    (bound : ∀ w, ok w → lo ≤ diff w) (positive : 0 < lo) :
    ∀ w, ok w → 0 < diff w := by
  intro w hw
  have := bound w hw
  omega

#print axioms AF01
#print axioms AF02
#print axioms AF03
#print axioms AF04
#print axioms AF05
