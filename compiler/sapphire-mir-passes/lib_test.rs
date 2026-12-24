use super::*;

#[test]
fn pass_manager_runs_verify_pass() {
    let mut pm = PassManager::new();
    pm.add_pass(VerifyPass::default());
    assert_eq!(pm.pass_names(), vec!["mir_verify"]);

    let mut valid = MirProgram::default();
    assert!(pm.run_all(&mut valid).is_ok());

    let mut invalid = MirProgram {
        schema_version: "not-semver".to_string(),
        ..Default::default()
    };
    assert!(pm.run_all(&mut invalid).is_err());
}

#[test]
fn standard_pipeline_registers_verify_drop_trait_coro_simplify_verify() {
    let pipeline = PassManager::standard_pipeline();
    assert_eq!(
        pipeline.pass_names(),
        vec![
            "mir_verify",
            "drop_elaboration",
            "trait_lowering",
            "coroutine_transform",
            "mir_simplify",
            "mir_verify"
        ]
    );
    let mut program = MirProgram::default();
    assert!(pipeline.run_all(&mut program).is_ok());
}
