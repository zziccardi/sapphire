//! Structural and type-invariant verifier for Sapphire MIR (`mir_verify`).
//!
//! Enforces every invariant specified in `docs/mir_design.md` before and after
//! MIR transformation passes, mirroring `sapphire/mir/verifier.py`.

mod body;
mod checks;
mod dataflow;
mod types;

use std::collections::{HashMap, HashSet};
use std::fmt;

use crate::ir::{MirFunction, MirGlobal, MirProgram, MIR_SCHEMA_MAJOR};
use crate::types::{FuncId, GlobalId, MirType, MirTypeDef, TypeDefId, TypeId};

/// Options controlling post-pass verification invariants.
#[derive(Debug, Clone, Copy, Default)]
pub struct VerifyOptions {
    /// Reject any remaining `MirType::TraitUnion` or `Callee::TraitMethod`.
    pub post_trait_lowering: bool,
    /// Reject any remaining `Terminator::Yield`.
    pub post_coroutine_transform: bool,
}

/// Error returned by `assert_valid_mir` when verification fails.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MirVerificationError {
    pub errors: Vec<String>,
}

impl fmt::Display for MirVerificationError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        writeln!(formatter, "MIR verification failed:")?;
        for error in &self.errors {
            writeln!(formatter, "  - {error}")?;
        }
        Ok(())
    }
}

impl std::error::Error for MirVerificationError {}

/// Parses a strict `MAJOR.MINOR.PATCH` `SemVer` string into numeric components.
fn parse_semver(raw: &str) -> Option<(u32, u32, u32)> {
    let mut parts = raw.split('.');
    let major = parts.next()?.parse().ok()?;
    let minor = parts.next()?.parse().ok()?;
    let patch = parts.next()?.parse().ok()?;
    if parts.next().is_some() {
        return None;
    }
    Some((major, minor, patch))
}

struct MirVerifier<'a> {
    program: &'a MirProgram,
    options: VerifyOptions,
    errors: Vec<String>,
    type_defs: HashMap<TypeDefId, &'a MirTypeDef>,
    func_ids: HashSet<FuncId>,
    funcs: HashMap<FuncId, &'a MirFunction>,
    globals: HashMap<GlobalId, &'a MirGlobal>,
}

impl<'a> MirVerifier<'a> {
    fn new(program: &'a MirProgram, options: VerifyOptions) -> Self {
        Self {
            program,
            options,
            errors: Vec::new(),
            type_defs: HashMap::new(),
            func_ids: HashSet::new(),
            funcs: HashMap::new(),
            globals: HashMap::new(),
        }
    }

    fn record_error(&mut self, message: impl Into<String>) {
        self.errors.push(message.into());
    }

    fn check_type_id(&mut self, type_id: TypeId, context: &str) -> Option<&'a MirType> {
        if let Some(mir_type) = self.program.types.get(type_id as usize) {
            Some(mir_type)
        } else {
            self.record_error(format!("{context}: invalid TypeId {type_id}"));
            None
        }
    }

    fn check_typedef_id(&mut self, def_id: TypeDefId, context: &str) -> Option<&'a MirTypeDef> {
        if let Some(type_def) = self.type_defs.get(&def_id).copied() {
            Some(type_def)
        } else {
            self.record_error(format!("{context}: invalid TypeDefId {def_id}"));
            None
        }
    }

    fn check_func_id(&mut self, func_id: FuncId, context: &str) {
        if !self.func_ids.contains(&func_id) {
            self.record_error(format!("{context}: invalid FuncId {func_id}"));
        }
    }

    fn verify_schema_version(&mut self) {
        let Some((major, _, _)) = parse_semver(&self.program.schema_version) else {
            self.record_error(format!(
                "invalid SemVer schema_version: {:?}",
                self.program.schema_version
            ));
            return;
        };
        // Minor/patch bumps are additive; only major mismatches break wire compatibility.
        if major != MIR_SCHEMA_MAJOR {
            self.record_error(format!(
                "incompatible schema_version major {major} (expected {MIR_SCHEMA_MAJOR})"
            ));
        }
    }

    fn verify_tables(&mut self) {
        for (index, type_def) in self.program.type_defs.iter().enumerate() {
            if type_def.id as usize != index {
                self.record_error(format!(
                    "type_defs[{index}]: id {} does not match index {index}",
                    type_def.id
                ));
            }
            self.type_defs.insert(type_def.id, type_def);
        }
        for (index, func) in self.program.functions.iter().enumerate() {
            if func.id as usize != index {
                self.record_error(format!(
                    "functions[{index}]: id {} does not match index {index}",
                    func.id
                ));
            }
            self.func_ids.insert(func.id);
            self.funcs.insert(func.id, func);
        }
        for (index, global) in self.program.globals.iter().enumerate() {
            if global.id as usize != index {
                self.record_error(format!(
                    "globals[{index}]: id {} does not match index {index}",
                    global.id
                ));
            }
            self.globals.insert(global.id, global);
        }
        if let Some(func_id) = self.program.init_globals {
            self.check_func_id(func_id, "program.init_globals");
        }
        if let Some(func_id) = self.program.entry_point {
            self.check_func_id(func_id, "program.entry_point");
        }
    }

    fn verify(mut self) -> Vec<String> {
        self.verify_schema_version();
        self.verify_tables();
        self.verify_types();
        self.verify_type_defs();
        self.verify_globals();
        for func in &self.program.functions {
            self.verify_function(func);
        }
        self.errors
    }
}

/// Verifies `program` and returns all structural invariant violations.
#[must_use]
pub fn verify_mir(program: &MirProgram, options: VerifyOptions) -> Vec<String> {
    MirVerifier::new(program, options).verify()
}

/// Returns `Ok(())` if `program` is valid, or `Err(MirVerificationError)`.
pub fn assert_valid_mir(
    program: &MirProgram,
    options: VerifyOptions,
) -> Result<(), MirVerificationError> {
    let errors = verify_mir(program, options);
    if errors.is_empty() {
        Ok(())
    } else {
        Err(MirVerificationError { errors })
    }
}

#[cfg(test)]
#[path = "../verifier_test.rs"]
mod tests;
