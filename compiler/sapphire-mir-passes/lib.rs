//! MIR transformation pass pipeline (`sapphire-mir-passes`).
//!
//! Hosts the ordered pass manager (`mir_verify`, `drop_elaboration`,
//! `trait_lowering`, `coroutine_transform`, `mir_simplify`) specified in
//! `docs/mir_design.md`.

#![forbid(unsafe_code)]

use sapphire_mir::{assert_valid_mir, MirProgram, MirVerificationError, VerifyOptions};

pub mod coroutine_transform;
pub mod drop_elaboration;
pub mod simplify;
pub mod trait_lowering;
mod util;

pub use coroutine_transform::CoroutineTransformPass;
pub use drop_elaboration::DropElaborationPass;
pub use simplify::MirSimplifyPass;
pub use trait_lowering::TraitLoweringPass;

/// A single transformation or verification pass operating on a `MirProgram`.
pub trait MirPass {
    /// Human-readable pass identifier used in diagnostics and logs.
    fn name(&self) -> &'static str;

    /// Executes the pass in place on `program`.
    fn run(&self, program: &mut MirProgram) -> Result<(), MirVerificationError>;
}

/// Pass that enforces `mir_verify` structural invariants.
#[derive(Debug, Default)]
pub struct VerifyPass {
    pub options: VerifyOptions,
}

impl MirPass for VerifyPass {
    fn name(&self) -> &'static str {
        "mir_verify"
    }

    fn run(&self, program: &mut MirProgram) -> Result<(), MirVerificationError> {
        assert_valid_mir(program, self.options)
    }
}

/// Ordered sequence of MIR passes executed before LLVM codegen.
#[derive(Default)]
pub struct PassManager {
    passes: Vec<Box<dyn MirPass>>,
}

impl PassManager {
    /// Creates an empty pass manager.
    #[must_use]
    pub fn new() -> Self {
        Self::default()
    }

    /// Creates the standard pre-codegen MIR pass pipeline:
    /// `mir_verify` -> `drop_elaboration` -> `trait_lowering` ->
    /// `coroutine_transform` -> `mir_simplify` -> `mir_verify`.
    #[must_use]
    pub fn standard_pipeline() -> Self {
        let mut manager = Self::new();
        manager.add_pass(VerifyPass::default());
        manager.add_pass(DropElaborationPass);
        manager.add_pass(TraitLoweringPass);
        manager.add_pass(CoroutineTransformPass);
        manager.add_pass(MirSimplifyPass);
        manager.add_pass(VerifyPass {
            options: VerifyOptions {
                post_trait_lowering: true,
                post_coroutine_transform: true,
            },
        });
        manager
    }

    /// Appends `pass` to the pipeline.
    pub fn add_pass(&mut self, pass: impl MirPass + 'static) {
        self.passes.push(Box::new(pass));
    }

    /// Returns the ordered names of registered passes.
    #[must_use]
    pub fn pass_names(&self) -> Vec<&'static str> {
        self.passes.iter().map(|pass| pass.name()).collect()
    }

    /// Runs every registered pass in order, stopping on the first error.
    pub fn run_all(&self, program: &mut MirProgram) -> Result<(), MirVerificationError> {
        for pass in &self.passes {
            pass.run(program)?;
        }
        Ok(())
    }
}

#[cfg(test)]
#[path = "lib_test.rs"]
mod tests;
