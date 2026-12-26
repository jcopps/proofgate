/-
  Intentionally flawed Lean 4 specification matching `demo/bad_email_validator.py`.
  `proofgate`'s Lean verifier must REJECT this file because it relies on `sorry`
  and models an unsound rule (`"@" ∈ email`).
-/

namespace ProofgateBadEmail

def badIsValidEmail (email : String) : Bool :=
  email.contains '@'

theorem bad_email_validator_is_sound (email : String) :
    badIsValidEmail email = true → email.length >= 5 := by
  sorry

end ProofgateBadEmail
