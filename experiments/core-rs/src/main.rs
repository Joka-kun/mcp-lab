[... output truncated ...]
 }),
            FixtureTool::DevPublishLocal => blocking!(move || {
                dev_workflow::dev_publish_local(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevPublishPreview => blocking!(move || {
                dev_workflow::dev_publish_preview(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevRebase => blocking!(move || {
                dev_workflow::dev_rebase(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevRecordPublication => blocking!(move || {
                dev_workflow::dev_record_publication(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevResume => blocking!(move || {
                dev_workflow::dev_resume(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevReview => blocking!(move || {
                dev_workflow::dev_review(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevSubmitPatch => blocking!(move || {
                dev_workflow::dev_submit_patch(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevWorkspaceContext => blocking!(move || {
                dev_workflow::dev_workspace_context(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevTasks => blocking!(move || {
                dev_tasks::dev_tasks(
                    &Fixture::open(&dir, writable)?,
                    params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevTaskSearch => blocking!(move || {
                dev_tasks::dev_task_search(
                    &Fixture::open(&dir, writable)?,
                    params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevTaskCreate => blocking!(move || {
                dev_tasks::dev_task_create(
                    &Fixture::open(&dir, writable)?,
                    params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevTaskUpdate => blocking!(move || {
                dev_tasks::dev_task_update(
                    &Fixture::open(&dir, writable)?,
                    params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevTaskComplete => blocking!(move || {
                dev_tasks::dev_task_complete(
                    &Fixture::open(&dir, writable)?,
                    params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevTaskDependency => blocking!(move || {
                dev_tasks::dev_task_dependency(
                    &Fixture::open(&dir, writable)?,
                    params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DocumentsCollections => {
                blocking!(codebase_docs::documents_collections)
            }
            FixtureTool::DocumentsList => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let collection_id = arg_string(&args, "collection_id")?;
                let path = arg_string(&args, "path")?;
                codebase_docs::documents_list(&collection_id, &path)
            }),
            FixtureTool::DocumentsRead => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let collection_id = arg_string(&args, "collection_id")?;
                let path = arg_string(&args, "path")?;
                codebase_docs::documents_read(&collection_id, &path)
            }),
            FixtureTool::CodebaseStatus => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let workspace_id = arg_string(&args, "workspace_id")?;
                let coverage = arg_opt_string_list(&args, "coverage_paths")?;
                codebase_docs::codebase_status(
                    &Fixture::open(&dir, writable)?,
                    &workspace_id,
                    coverage,
                )
            }),
            FixtureTool::CodebaseIndex => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let workspace_id = arg_string(&args, "workspace_id")?;
                let expected_head_sha = arg_string(&args, "expected_head_sha")?;
                let coverage_paths = arg_string_list(&args, "coverage_paths")?;
                let mode = arg_string(&args, "mode")?;
                let reuse_fresh = arg_bool(&args, "reuse_fresh", false)?;
                codebase_docs::codebase_index(
                    &Fixture::open(&dir, writable)?,
                    &workspace_id,
                    &expected_head_sha,
                    coverage_paths,
                    &mode,
                    reuse_fresh,
                )
            }),
            FixtureTool::CodebaseSearch => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let workspace_id = arg_string(&args, "workspace_id")?;
                let query = arg_string(&args, "query")?;
                let coverage_paths = arg_string_list(&args, "coverage_paths")?;
                let limit = arg_i64(&args, "limit", 50)?;
                let offset = arg_i64(&args, "offset", 0)?;
                codebase_docs::codebase_search(
                    &Fixture::open(&dir, writable)?,
                    &workspace_id,
                    &query,
                    coverage_paths,
                    limit,
                    offset,
                )
            }),
            FixtureTool::CodebaseTrace => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let workspace_id = arg_string(&args, "workspace_id")?;
                let function_name = arg_string(&args, "function_name")?;
                let coverage_paths = arg_string_list(&args, "coverage_paths")?;
                let direction = arg_string(&args, "direction")?;
                let depth = arg_i64(&args, "depth", 3)?;
                let limit = arg_i64(&args, "limit", 50)?;
                codebase_docs::codebase_trace(
                    &Fixture::open(&dir, writable)?,
                    &workspace_id,
                    &function_name,
                    coverage_paths,
                    &direction,
                    depth,
                    limit,
                )
            }),
            FixtureTool::HostTargets => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let target = arg_opt_string(&args, "target")?;
                infrastructure::host_targets(target.as_deref())
            }),
            FixtureTool::HostAdd => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let target = arg_string(&args, "target")?;
                let ssh = arg_string(&args, "ssh")?;
                infrastructure::host_add(&target, &ssh)
            }),
            FixtureTool::HostRemove => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let target = arg_string(&args, "target")?;
                let confirmed = arg_bool(&args, "confirmed", false)?;
                infrastructure::host_remove(&target, confirmed)
            }),
            FixtureTool::HostTerminal => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<infrastructure::TerminalRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || infrastructure::host_terminal(&request))
            }
            FixtureTool::HostSudo => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<infrastructure::SudoRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || infrastructure::host_sudo(&request))
            }
            FixtureTool::HostDiagnostics => {
                blocking!(infrastructure::host_diagnostics)
            }
            FixtureTool::DockerInventory => {
                blocking!(infrastructure::docker_inventory)
            }
            FixtureTool::InfrastructureTargets => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let include_disabled = arg_bool(&args, "include_disabled", false)?;
                infrastructure::infrastructure_targets(include_disabled)
            }),
            FixtureTool::InfrastructurePolicy => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let target_id = arg_string(&args, "target_id")?;
                let operation_id = arg_string(&args, "operation_id")?;
                let arguments = match args.get("arguments") {
                    None | Some(serde_json::Value::Null) => None,
                    Some(value) => Some(value.clone()),
                };
                infrastructure::infrastructure_policy(&target_id, &operation_id, arguments.as_ref())
            }),
            FixtureTool::InfrastructurePlan => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<infrastructure::PlanRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || infrastructure::infrastructure_plan(&request))
            }
            FixtureTool::InfrastructureConfirm => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<infrastructure::ConfirmRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || { infrastructure::infrastructure_confirm(&request) })
            }
            FixtureTool::InfrastructureRecovery => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<infrastructure::RecoveryRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || { infrastructure::infrastructure_recovery(&request) })
            }
            FixtureTool::InfrastructureExecute => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let plan_id = arg_string(&args, "plan_id")?;
                infrastructure::infrastructure_execute(&plan_id)
            }),
            FixtureTool::InfrastructureReconcile => {
                blocking!(infrastructure::infrastructure_reconcile)
            }
            FixtureTool::LabStatus => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let access_profile = arg_string(&args, "access_profile")?;
                lab::lab_status(&Fixture::open(&dir, writable)?, &access_profile)
            }),
            FixtureTool::LabBackup => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let action = arg_string(&args, "action")?;
                let reference = arg_opt_string(&args, "reference")?;
                let confirmed = arg_bool(&args, "confirmed", false)?;
                lab::lab_backup(
                    &Fixture::open(&dir, writable)?,
                    writable,
                    &action,
                    reference.as_deref(),
                    confirmed,
                )
            }),
            FixtureTool::LabUpdateStatus => async_work!(lab::lab_update_status()),
            FixtureTool::LabUpdatePreview => async_work!(lab::lab_update_preview(
                params.arguments.unwrap_or_default(),
            )),
            FixtureTool::LabUpdateApply => {
                async_work!(lab::lab_update_apply(params.arguments.unwrap_or_default()))
            }
            FixtureTool::LabUpdateRollback => async_work!(lab::lab_update_rollback(
                params.arguments.unwrap_or_default(),
            )),
            FixtureTool::LabUpdateHistory => async_work!(lab::lab_update_history(
                params.arguments.unwrap_or_default(),
            )),
            FixtureTool::OpenspecArchive => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<extras::ArchiveRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::openspec_archive(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::OpenspecCreateChange => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<extras::CreateChangeRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::openspec_create_change(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::OpenspecInstructions => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<extras::InstructionsRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::openspec_instructions(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::OpenspecWriteArtifact => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<extras::WriteArtifactRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::openspec_write_artifact(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::ProjectGitInspect => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let workspace_id = arg_string(&args, "workspace_id")?;
                extras::project_git_inspect(&Fixture::open(&dir, writable)?, &workspace_id)
            }),
            FixtureTool::ProjectGitCompare => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<extras::CompareRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::project_git_compare(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::ProjectGitMergePreview => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<extras::MergePreviewRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::project_git_merge_preview(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::ProjectGitMergeApply => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let plan_id = arg_string(&args, "plan_id")?;
                let confirmed = arg_bool(&args, "confirmed", false)?;
                extras::project_git_merge_apply(
                    &Fixture::open(&dir, writable)?,
                    &plan_id,
                    confirmed,
                )
            }),
            FixtureTool::ProjectImport => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<extras::ImportRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::project_import(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::ProjectMove => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) =
                    serde_json::from_value::<extras::MoveRequest>(serde_json::Value::Object(args))
                else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::project_move(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::WorkspaceRepairPreview => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<extras::RepairPreviewRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::workspace_repair_preview(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::WorkspaceRepair => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<extras::RepairRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::workspace_repair(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::WorkspaceStoreMigrate => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<extras::StoreMigrateRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::workspace_store_migrate(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::WorkspaceMigrationRollback => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let workspace_id = arg_string(&args, "workspace_id")?;
                let confirmed = arg_bool(&args, "confirmed", false)?;
                extras::workspace_migration_rollback(
                    &Fixture::open(&dir, writable)?,
                    &workspace_id,
                    confirmed,
                )
            }),
            FixtureTool::WorkspaceUnregister => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<extras::UnregisterRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::workspace_unregister(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::NoArgs(read) => {
                if params.arguments.is_some_and(|args| !args.is_empty()) {
                    return Err(ErrorData::invalid_params(
                        "inventory tools take no arguments",
                        None,
                    ));
                }
                blocking!(move || read(&Fixture::open(&dir, writable)?))
            }
            FixtureTool::OneString { argument, read } => {
                let mut args = params.arguments.unwrap_or_default();
                if args.keys().any(|key| key != argument) {
                    return Err(ErrorData::invalid_params(
                        format!("{} accepts only {argument}", params.name),
                        None,
                    ));
                }
                let Some(serde_json::Value::String(value)) = args.remove(argument) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(format!(
                        "{} requires a string {argument}",
                        params.name
                    ))])
                    .into());
                };
                blocking!(move || read(&Fixture::open(&dir, writable)?, &value))
            }
            FixtureTool::OpenSpecNative(tool) => {
                let args = params.arguments.unwrap_or_default();
                if args.keys().any(|key| !tool.permits(key)) {
                    return Err(ErrorData::invalid_params(
                        "native OpenSpec tools accept only declared arguments",
                        None,
                    ));
                }
                blocking!(move || {
                    openspec_native::call(
                        &Fixture::open(&dir, writable)?,
                        tool,
                        serde_json::Value::Object(args),
                    )
                })
            }
            FixtureTool::OpenSpecArtifact => {
                let args = params.arguments.unwrap_or_default();
                reject_undeclared(
                    &args,
                    openspec::ARGUMENTS,
                    "openspec_read_artifact accepts only declared arguments",
                )?;
                let Ok(request) = serde_json::from_value(serde_json::Value::Object(args)) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(
                        "openspec_read_artifact requires workspace_id, change and artifact strings; capability is optional",
                    )])
                    .into());
                };
                blocking!(move || {
                    openspec::read_artifact(&Fixture::open(&dir, writable)?, &request)
                })
            }
        };
        let result = match task {
            Some(Ok(payload)) => payload.into_result(),
            Some(Err(error)) => {
                // Expose only fixed domain messages, never parser details or process stderr.
                let message = if matches!(
                    read,
                    FixtureTool::OpenSpecNative(openspec_native::Tool::List)
                ) {
                    error
                        .downcast_ref::<openspec_native::ReadError>()
                        .map_or_else(|| unavailable.into(), ToString::to_string)
                } else if let Some(domain) = error.downcast_ref::<dev_queue::QueueError>() {
                    format!("{unavailable}: {domain}")
                } else if let Some(domain) = error.downcast_ref::<test_profiles::ProfileError>() {
                    format!("{unavailable}: {domain}")
                } else if let Some(domain) = error.downcast_ref::<ArgumentError>() {
                    format!("{unavailable}: {domain}")
                } else if let Some(domain) = error.downcast_ref::<workspace_files::ReadError>() {
                    format!("{unavailable}: {domain}")
                } else if let Some(domain) = error.downcast_ref::<migration_receipt::StatusError>()
                {
                    format!("{unavailable}: {domain}")
                } else if let Some(domain) = error.downcast_ref::<store_migration::PreviewError>() {
                    format!("{unavailable}: {domain}")
                } else if let Some(domain) = error.downcast_ref::<workflow_runs::RunError>() {
                    format!("{unavailable}: {domain}")
                } else {
                    unavailable.into()
                };
                CallToolResult::error(vec![ContentBlock::text(message)])
            }
            _ => CallToolResult::error(vec![ContentBlock::text(unavailable)]),
        };
        Ok(result.into())
    }
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<(), Failure> {
    let mut args = env::args_os().skip(1);
    let first = args.next();
    if first.as_deref() == Some(std::ffi::OsStr::new("workspace")) {
        std::process::exit(workspace_cli::run(args));
    }
    let profile = match first {
        None => Profile::Full,
        Some(flag) if flag == "--read-only" => Profile::ReadOnly,
        Some(flag) if flag == "--project-management" => Profile::ProjectManagement,
        Some(_) => return Err("unsupported fixture profile".into()),
    };
    if args.next().is_some() {
        return Err("fixture profiles are mutually exclusive".into());
    }
    let writable = match env::var_os("MCP_LAB_SPIKE_WRITABLE") {
        None => false,
        Some(value) if value == "1" => true,
        Some(_) => return Err("MCP_LAB_SPIKE_WRITABLE must be explicitly 1 or unset".into()),
    };
    let server = Spike {
        dir: env::var_os("MCP_LAB_SPIKE_DIR")
            .ok_or("MCP_LAB_SPIKE_DIR is required")?
            .into(),
        writable,
        queue_fixture: env::var_os("MCP_LAB_SPIKE_QUEUE").is_some_and(|value| value == "1"),
        profile,
        sessions: sessions::Sessions::new()?,
        blocking: Arc::new(Semaphore::new(
            std::thread::available_parallelism().map_or(1, |count| count.get()),
        )),
        tools: DESCRIPTORS
            .iter()
            .map(|(descriptor, read, unavailable)| {
                Ok(Entry {
                    tool: serde_json::from_str(descriptor)?,
                    read: *read,
                    unavailable,
                })
            })
            .collect::<Result<_, serde_json::Error>>()?,
    };
    server.serve(stdio()).await?.waiting().await?;
    Ok(())
}

#[cfg(test)]
mod workflow_contract;

#[cfg(test)]
mod argument_tests {
    use super::*;
    use serde_json::json;

    fn args(value: serde_json::Value) -> serde_json::Map<String, serde_json::Value> {
        serde_json::from_value(value).unwrap()
    }

    #[test]
    fn workspace_argument_requires_a_string_id() {
        assert_eq!(
            workspace_argument(&args(json!({"workspace_id": "w"}))).unwrap(),
            "w"
        );
        assert!(workspace_argument(&args(json!({}))).is_err());
        assert!(workspace_argument(&args(json!({"workspace_id": 42}))).is_err());
    }
}

#[cfg(test)]
mod blocking_admission_tests {
    use super::*;
    use std::{future::Future, task::Poll};
    use tokio::sync::oneshot;

    #[tokio::test]
    async fn cancellation_keeps_slot_until_blocking_work_exits() {
        let slots = Arc::new(Semaphore::new(1));
        let (started_tx, started_rx) = oneshot::channel();
        let (release_tx, release_rx) = std::sync::mpsc::channel();
        let worker_slots = Arc::clone(&slots);
        let request = tokio::spawn(async move {
            run_blocking(&worker_slots, std::future::pending(), move || {
                started_tx.send(()).unwrap();
                release_rx.recv().unwrap();
            })
            .await
        });
        started_rx.await.unwrap();
        request.abort();
        assert!(request.await.unwrap_err().is_cancelled());
        let retained = slots.try_acquire().is_err();
        release_tx.send(()).unwrap();
        assert!(retained);
        assert_eq!(
            run_blocking(&slots, std::future::pending(), || 42).await,
            Some(42)
        );
    }

    #[tokio::test]
    async fn cancelled_waiter_never_starts_blocking_work() {
        let slots = Arc::new(Semaphore::new(1));
        let occupied = slots.acquire().await.unwrap();
        let started = Arc::new(std::sync::atomic::AtomicBool::new(false));
        let flag = Arc::clone(&started);
        let mut queued = Box::pin(run_blocking(&slots, std::future::pending(), move || {
            flag.store(true, std::sync::atomic::Ordering::SeqCst);
        }));
        std::future::poll_fn(|cx| {
            assert!(queued.as_mut().poll(cx).is_pending());
            Poll::Ready(())
        })
        .await;
        drop(queued);
        drop(occupied);
        assert_eq!(
            run_blocking(&slots, std::future::pending(), || 7).await,
            Some(7)
        );
        assert!(!started.load(std::sync::atomic::Ordering::SeqCst));
    }

    #[tokio::test]
    async fn cancellation_signal_prevents_queued_work() {
        let slots = Arc::new(Semaphore::new(1));
        let occupied = slots.acquire().await.unwrap();
        let (cancel_tx, cancel_rx) = oneshot::channel();
        let started = Arc::new(std::sync::atomic::AtomicBool::new(false));
        let flag = Arc::clone(&started);
        let mut queued = Box::pin(run_blocking(
            &slots,
            async {
                let _ = cancel_rx.await;
            },
            move || {
                flag.store(true, std::sync::atomic::Ordering::SeqCst);
            },
        ));
        std::future::poll_fn(|cx| {
            assert!(queued.as_mut().poll(cx).is_pending());
            Poll::Ready(())
        })
        .await;
        cancel_tx.send(()).unwrap();
        drop(occupied);
        assert_eq!(queued.await, None);
        assert!(!started.load(std::sync::atomic::Ordering::SeqCst));
    }

    #[tokio::test]
    async fn cancellation_signal_retains_running_permit() {
        let slots = Arc::new(Semaphore::new(1));
        let (cancel_tx, cancel_rx) = oneshot::channel();
        let (started_tx, started_rx) = oneshot::channel();
        let (release_tx, release_rx) = std::sync::mpsc::channel();
        let worker_slots = Arc::clone(&slots);
        let request = tokio::spawn(async move {
            run_blocking(
                &worker_slots,
                async {
                    let _ = cancel_rx.await;
                },
                move || {
                    started_tx.send(()).unwrap();
                    release_rx.recv().unwrap();
                },
            )
            .await
        });
        started_rx.await.unwrap();
        cancel_tx.send(()).unwrap();
        assert_eq!(request.await.unwrap(), None);
        let retained = slots.try_acquire().is_err();
        release_tx.send(()).unwrap();
        assert!(retained);
        assert_eq!(
            run_blocking(&slots, std::future::pending(), || 42).await,
            Some(42)
        );
    }
}
