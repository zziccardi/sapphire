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
