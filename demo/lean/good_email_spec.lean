/-
  Pure Lean 4 (no Mathlib, no `sorry`, no `native_decide`) formal specification
  and kernel-checked proofs for the structural email validation invariants
  enforced by `demo/good_email_validator.py`.
-/

namespace ProofgateEmail

def splitOnCharAux (sep : Char) (acc : List Char) : List Char → List (List Char)
  | [] => [acc.reverse]
  | c :: rest =>
    if c == sep then
      acc.reverse :: splitOnCharAux sep [] rest
    else
      splitOnCharAux sep (c :: acc) rest

def splitOnChar (chars : List Char) (sep : Char) : List (List Char) :=
  splitOnCharAux sep [] chars

def hasWhitespace (chars : List Char) : Bool :=
  chars.any Char.isWhitespace

def countAt (chars : List Char) : Nat :=
  chars.foldl (fun acc c => if c == '@' then acc + 1 else acc) 0

def hasConsecutiveDots : List Char → Bool
  | '.' :: '.' :: _ => true
  | _ :: rest => hasConsecutiveDots rest
  | [] => false

def isValidDomainChar (c : Char) : Bool :=
  c.isAlphanum || c == '.' || c == '-'

def isValidLocalChar (c : Char) : Bool :=
  c.isAlphanum || c == '.' || c == '_' || c == '%' || c == '+' || c == '-'

def isValidLabel (cs : List Char) : Bool :=
  !cs.isEmpty && cs.head? != some '-' && cs.getLast? != some '-'

def isValidEmailChars (chars : List Char) : Bool :=
  if hasWhitespace chars then false
  else if countAt chars != 1 then false
  else
    match splitOnChar chars '@' with
    | [lcs, dcs] =>
      let labels := splitOnChar dcs '.'
      let tld := labels.getLastD []
      !lcs.isEmpty &&
      !dcs.isEmpty &&
      lcs.head? != some '.' &&
      lcs.getLast? != some '.' &&
      !hasConsecutiveDots lcs &&
      lcs.all isValidLocalChar &&
      dcs.head? != some '.' &&
      dcs.getLast? != some '.' &&
      !hasConsecutiveDots dcs &&
      dcs.all isValidDomainChar &&
      labels.length >= 2 &&
      labels.all isValidLabel &&
      tld.length >= 2 &&
      tld.all Char.isAlpha
    | _ => false

def isValidEmail (email : String) : Bool :=
  isValidEmailChars email.toList

theorem valid_simple : isValidEmail "alice@example.com" = true := by
  decide

theorem valid_subaddress : isValidEmail "alice.smith+tag@sub.example.org" = true := by
  decide

theorem rejects_empty : isValidEmail "" = false := by
  decide

theorem rejects_bare_at : isValidEmail "@" = false := by
  decide

theorem rejects_missing_domain : isValidEmail "alice@" = false := by
  decide

theorem rejects_missing_local : isValidEmail "@example.com" = false := by
  decide

theorem rejects_no_tld_dot : isValidEmail "alice@localhost" = false := by
  decide

theorem rejects_double_dot : isValidEmail "alice@example..com" = false := by
  decide

theorem rejects_leading_domain_dot : isValidEmail "alice@.example.com" = false := by
  decide

theorem rejects_whitespace : isValidEmail "alice smith@example.com" = false := by
  decide

theorem rejects_multiple_at : isValidEmail "a@b@c.com" = false := by
  decide

theorem rejects_short_tld : isValidEmail "alice@example.c" = false := by
  decide

theorem requires_single_at (chars : List Char) (h : countAt chars != 1) :
    isValidEmailChars chars = false := by
  unfold isValidEmailChars
  split
  · rfl
  · simp

theorem rejects_any_whitespace (chars : List Char) (h : hasWhitespace chars = true) :
    isValidEmailChars chars = false := by
  unfold isValidEmailChars
  simp [h]

end ProofgateEmail
