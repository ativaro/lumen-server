// r24: the task body, its tool listener and the tools share one deeply nested future type.
#![recursion_limit = "256"]
mod about;
pub mod access;
mod account_sign_in;
pub mod api;
mod audio;
mod audio_media; // audio
mod audio_note;
mod audio_records;
mod audio_setup;
mod bridge_versions;
pub mod chart_init; // chart: the init container of the Helm chart
pub mod container_install; // audio // audio
mod held;
pub mod http_probe; // health checks of the images and the chart test
mod look;
pub mod server_backup;
mod update_window;

pub mod server_updates; // the admin bridge to the update service and its maintenance marker
// backups-admin
mod automation_policy;
mod backups_admin;
mod bookmarks;
mod calendar_accounts;
mod calendar_dav;
mod calendar_events;
mod calendar_google;
mod calendar_ical;
mod calendar_invitation_document;
mod calendar_invitations;
mod calendar_oauth;
mod calendar_proposals;
mod calendar_provider;
mod calendar_read;
mod calendar_recurrence;
mod calendar_remote;
mod calendar_search;
mod calendar_series;
mod calendar_shared;
mod calendar_sync;
mod calendar_timezone;
mod calendar_tool;
mod calendar_view;
mod chat;
mod chat_forward;
mod chat_guests;
mod chat_links;
mod chat_marks;
mod chat_meeting_dates;
mod chat_meetings;
mod chat_note;
mod chat_tool;
mod chat_typing;
mod code_authoring;
mod code_block_runs;
mod code_block_triggers;
mod code_condition;
mod code_content;
// code-content
mod code_content_api;
mod code_content_extensions;
mod code_content_preferences;
mod code_content_tasks;
mod code_context;
mod code_events; // code-events
mod code_flow;
mod code_git_access;
mod code_library;
mod code_mail;
mod code_plan;
// code-preview
mod code_preview;
mod code_preview_results;
mod code_preview_socket;
mod code_result;
// code-runtime
mod code_runtime;
mod code_service_events;
mod code_source;
// code-targets
mod code_targets;
mod code_targets_mcp;
mod code_tree;
mod code_v3;
mod code_workflow;
mod code_writes; // code-writes
pub mod compose_pdf;
pub mod document_export;
mod document_index;
mod document_jobs;
mod document_page;
mod document_read;
mod document_source;
mod document_tool;
mod document_write;
mod documents;
mod drive;
mod drive_edit;
mod drive_listing;
mod drive_share;
mod drive_upload;
mod drive_zip;
mod engine_process;
mod engine_response;
mod engine_session;
mod english;
mod events;
mod file_content;
mod file_copy;
mod file_read;
mod file_save;
mod file_storage;
mod file_upload;
pub mod file_write;
pub mod hints;
mod inbox_accounts;
mod inbox_bridge;
mod infrastructure;
mod infrastructure_accounts;
mod infrastructure_advisories;
mod infrastructure_changes;
mod infrastructure_desired;
mod infrastructure_guides;
mod infrastructure_incidents;
mod infrastructure_metrics;
mod infrastructure_outposts;
mod infrastructure_probe;
mod infrastructure_settings;
mod infrastructure_shares;
mod infrastructure_standing;
mod infrastructure_wishes;
mod object_format;
mod storage_hold;
mod trash_tool;
// inbox-calendar
mod due_work;
mod inbox_attachment_upload;
mod inbox_attachments;
mod inbox_calendar;
mod inbox_change;
mod inbox_chat;
mod inbox_contact_tool;
mod inbox_contacts;
mod inbox_download;
mod inbox_draft_files;
pub mod inbox_draft_tool;
mod inbox_draft_write;
mod inbox_drafts;
mod inbox_drive;
mod inbox_handoffs;
mod inbox_identity;
mod inbox_images;
mod inbox_incoming;
mod inbox_links;
mod inbox_messages;
mod inbox_metadata;
mod inbox_oauth;
mod inbox_oauth_confirm;
mod inbox_preferences;
mod inbox_recipients;
mod inbox_rules;
mod inbox_search;
pub mod inbox_send;
mod inbox_sync;
mod inbox_sync_job;
mod inbox_task_tool;
mod inbox_tasks;
mod inbox_templates;
mod knowledge_permissions;
mod livekit;
mod mail_actions;
mod mail_body;
mod mail_copy;
mod mail_discovery;
mod mail_dns;
mod mail_document;
mod mail_folders;
mod mail_forward;
mod mail_google;
mod mail_headers;
mod mail_html;
mod mail_messages;
mod mail_oauth;
mod mail_outbound;
mod mail_sender;
mod mail_smtp;
mod mail_transport;
mod mcp_client;
mod mcp_connections;
mod mcp_desktop;
pub use livekit::prepare_at_start as prepare_meetings;
pub use mcp_desktop::close as close_programs;
mod mcp_frames;
mod mcp_grants;
mod mcp_household;
mod mcp_oauth;
mod mcp_oauth_protocol;
mod mcp_oauth_tokens;
mod mcp_paired;
#[cfg(debug_assertions)]
pub use mcp_paired::call_seam as paired_mcp_seam;
pub mod chat_said;
mod mcp_questions;
mod mcp_receipts;
mod mcp_schema;
mod mcp_sessions;
mod mcp_tasks;
mod mcp_transport;
mod mcp_vault;
mod media_catalog;
pub mod meeting_recording;
mod meeting_script; // chat_said: the text of voice messages
pub use meeting_script::{closing as close_meetings, resumed as resume_meetings};
pub mod engine_program; // the engine's program, fetched where the images come without it
mod memory_cache;
mod memory_context;
mod memory_encoder; // encoder
pub mod memory_install; // encoder
mod memory_lifecycle;
mod memory_model;
mod memory_preferences;
mod memory_proposals;
mod memory_retrieval;
mod memory_sources;
mod memory_support;
mod memory_sync;
mod memory_tool;
mod mobile_events;
mod native_context;
mod note_assets;
mod note_capture;
mod note_checklist;
mod note_collections;
pub mod note_create;
mod note_merge;
mod note_tags;
mod note_tool;
mod notes;
pub mod pdf_codec;
mod persona;
mod photo_albums;
mod photo_analysis_publish;
mod photo_batches;
mod photo_catalog;
pub mod photo_codec;
mod photo_discover;
mod photo_groups;
mod photo_history;
mod photo_import;
mod photo_import_copy;
pub mod photo_import_job;
mod photo_labels;
mod photo_library;
mod photo_locked;
mod photo_locked_upload;
mod photo_media;
mod photo_note;
mod photo_organize;
mod photo_places;
mod photo_producer;
pub mod photo_publish;
pub mod photo_raster;
mod photo_recipe;
mod photo_submit;
mod photo_timeline;
mod project_capture;
mod project_chat;
mod project_code;
mod project_collections;
mod project_edit;
mod project_items;
mod project_links;
mod project_members;
mod project_questions;
mod project_source;
mod project_sources;
mod project_tasks;
mod project_view;
mod proposal_api;
pub mod queue;
mod reader_marks;
mod routine_jobs;
pub mod speakers;
mod task_access;
mod task_api;
mod task_approvals;
mod task_claim;
mod task_control;
mod task_create;
mod task_device;
mod task_handoff;
mod task_library;
mod task_read;
mod task_rerun;
mod task_sources;
mod telemetry;
mod tls_pin;
pub mod tool;
mod tool_approval;
mod tool_contract;
pub mod translate;
mod vault_catalogue;
// vault: native Vault and storage APIs
mod vault_shared;
mod vault_sync;
mod vault_unlock;
// vault2: one-use Vault consent execution and Vault agent tools; storage administration and setup assistant
mod storage_admin;
mod vault_use;

mod project_item_edit;

mod acts;
mod acts_house;
mod acts_mail;
mod acts_tool;
mod mounted_sources;
mod news;

mod notification_actions;
mod notification_delivery;
mod notification_preferences;
mod notification_sources;
mod notification_tool;
mod notifications;
mod passwords;
mod project_reminders;
mod routine_clock;
mod routine_events;
mod routines;
mod subtask;
mod wake;

mod project_file_updates;

mod search; // one search for all apps
mod service_access;
mod service_calls;
mod service_client; // one call of a tool of a connected service, for the apps and the house
#[cfg(debug_assertions)]
pub use service_client::seam as service_call_seam;
mod service_config;
mod service_directory; // known services, each with what is needed to connect it
mod service_jobs;
mod service_login; // the sign-in of a service that wants one before a call
mod service_origins;
mod service_questions; // a connected service asks in the middle of an app's call

mod project_output;
mod project_output_data;
mod project_output_media;
mod project_output_render;
mod project_output_status;
mod project_outputs;
mod project_question;

mod conversation_context;
mod conversation_delete;
mod conversation_read;
mod database_budget;
mod desktop_artifact;
mod own_model;
mod project_tool;
mod proposal_decision;
mod proposal_sources;
mod provider;
mod provider_models;
mod service_decision;
mod token_usage;
mod torn_answer;

pub mod tool_host;
mod tool_proxy;

mod context_api;

pub mod paired_tasks;
pub mod task_context;

mod process_group;

mod mobile_push;
pub mod push_background;
mod push_provider;
mod taskexec; // taskexec: native lumen.execute body
#[cfg(debug_assertions)]
pub use taskexec::dispatch_seam as tool_dispatch_seam;
mod taskexec_context; // taskexec: model context of a running task
mod taskexec_engine; // taskexec: engine orchestration of one model run
mod taskexec_inbox; // taskexec: native lumen.inbox.process body
mod taskexec_later; // taskexec: a run waits for a model provider that takes no request for now
mod taskexec_resume; // taskexec: a run continues in its engine session
mod taskexec_said; // taskexec: what the person writes while a run works
mod web_push;
pub mod worker; // worker: native job owner

// assistant-tools
mod assistant_activity;
mod assistant_catalogue;
mod assistant_skills;
// devices
mod devices_bridge;
mod devices_lifecycle;
mod devices_registry;
// devices2
mod code_tools; // r24: Code automation tools of the assistant and paired MCP
pub mod coderun;
use lumen_computer_files as computer_files; // one shared implementation for both computers
mod device_actions;
mod device_management;
pub mod diagnostics;
mod file_transfer; // a file from one of the person's places to another
mod inbox_tools;
mod media_tools; // r24: Audio Studio tools of the assistant
pub mod migrate; // r24: native schema migrations and first-start files
mod ops_tools;
mod outflow;
pub mod own_computer; // Lumen's own computer on the Server: its service and its tools
mod service_tool; // the tools of the services a person handed to a task
mod taskexec_audio; // r24: local speech recognition and synthesis of a task
mod taskexec_device; // r24: phone grants of a running task
mod taskexec_pdf; // r24: the model exchange of a Compose PDF job
mod taskexec_photo; // r24: photo previews, edits, text recognition, analysis and imports
mod taskexec_routine; // r24: the saved routine of a run, held until its publication
mod tool_dispatch; // r24: task-bound tool dispatcher of the native worker
mod tool_lazy; // tools a run loads when it needs them (`lumen_tool_describe`, `lumen_tool_call`)
mod tool_remote; // r24: remote MCP connections of a native task run
mod waiting; // a bounded line before password checks and file transfers
mod web_tools; // r24: public web reader, search and weather tools // r24: host, app, device and backup tools of the assistant // r24: Inbox read tools of the assistant // code-runtime: the project runtime service
