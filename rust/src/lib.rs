// r24: the task body, its tool listener and the tools share one deeply nested future type.
#![recursion_limit = "256"]
mod about;
pub mod access;
pub mod account_read;
pub mod account_sign_in;
#[path = "api_error.rs"]
pub mod api;
pub mod audio;
pub mod audio_media; // audio
pub mod audio_records;
pub mod audio_setup;
mod bridge_versions;
pub mod held;
mod look;
mod s3_origin;
pub mod server_backup;
pub mod server_key;
mod update_window;

pub mod server_updates; // the admin bridge to the update service and its maintenance marker
// backups-admin
mod automation_policy;
pub mod backups_admin;
pub mod bookmarks;
pub mod calendar_accounts;
mod calendar_dav;
pub mod calendar_events;
pub mod calendar_google;
pub mod calendar_ical;
pub mod calendar_oauth;
pub mod calendar_proposals;
mod calendar_provider;
pub mod calendar_read;
mod calendar_recurrence;
pub mod calendar_remote;
pub mod calendar_search;
pub mod calendar_series;
pub mod calendar_shared;
mod calendar_sync;
pub mod calendar_timezone;
mod calendar_tool;
pub mod calendar_view;
pub mod chat;
pub mod chat_guests;
pub mod chat_links;
pub mod chat_marks;
mod chat_meeting_dates;
pub mod chat_meetings;
pub mod chat_note;
mod chat_tool;
pub mod code_authoring;
pub mod code_block_runs;
pub mod code_block_triggers;
mod code_condition;
pub mod code_content;
// code-content
pub mod code_content_preferences;
pub mod code_context;
pub mod code_events; // code-events
pub mod code_flow;
pub mod code_git_access;
pub mod code_library;
mod code_mail;
mod code_plan;
// code-preview
pub mod code_preview;
mod code_preview_socket;
mod code_result;
// code-runtime
pub mod code_runtime;
mod code_source;
// code-targets
pub mod code_targets;
mod code_tree;
mod code_v3;
mod code_workflow;
pub mod code_writes; // code-writes
pub mod compose_pdf;
pub mod document_export;
pub mod document_index;
mod document_jobs;
mod document_page;
pub mod document_read;
pub mod document_source;
mod document_tool;
pub mod document_write;
pub mod documents;
pub mod drive;
pub mod drive_edit;
pub mod drive_listing;
pub mod drive_share;
pub mod drive_upload;
pub mod engine_process;
mod engine_response;
mod engine_session;
pub mod english;
pub mod events;
pub mod file_content;
pub mod file_copy;
pub mod file_read;
pub mod file_storage;
pub mod file_upload;
pub mod file_write;
pub mod inbox_accounts;
pub mod inbox_bridge;
pub mod infrastructure;
mod infrastructure_accounts;
pub mod infrastructure_advisories;
pub mod infrastructure_changes;
pub mod infrastructure_desired;
pub mod infrastructure_guides;
pub mod infrastructure_incidents;
pub mod infrastructure_metrics;
pub mod infrastructure_outposts;
pub mod infrastructure_probe;
pub mod infrastructure_settings;
pub mod infrastructure_shares;
pub mod infrastructure_standing;
pub mod infrastructure_wishes;
mod object_format;
mod storage_hold;
mod trash_tool;
// inbox-calendar
mod due_work;
pub mod inbox_attachment_upload;
pub mod inbox_attachments;
pub mod inbox_calendar;
mod inbox_change;
pub mod inbox_chat;
mod inbox_contact_tool;
pub mod inbox_contacts;
mod inbox_draft_files;
pub mod inbox_draft_tool;
pub mod inbox_draft_write;
pub mod inbox_drafts;
pub mod inbox_drive;
pub mod inbox_identity;
pub mod inbox_images;
pub mod inbox_incoming;
pub mod inbox_messages;
pub mod inbox_metadata;
pub mod inbox_oauth;
pub mod inbox_preferences;
pub mod inbox_recipients;
pub mod inbox_rules;
pub mod inbox_search;
pub mod inbox_send;
pub mod inbox_sync;
mod inbox_sync_job;
mod inbox_task_tool;
pub mod inbox_tasks;
pub mod inbox_templates;
pub mod live; // live talking: her voice provider and the session it opens for her browser
mod livekit;
pub mod mail_actions;
mod mail_body;
pub mod mail_copy;
mod mail_discovery;
mod mail_dns;
mod mail_document;
pub mod mail_folders;
mod mail_forward;
pub mod mail_google;
mod mail_headers;
mod mail_html;
pub mod mail_messages;
pub mod mail_oauth;
mod mail_outbound;
pub mod mail_sender;
mod mail_smtp;
pub mod mail_transport;
mod mcp_client;
pub mod mcp_connections;
pub mod mcp_desktop;
pub use livekit::prepare_at_start as prepare_meetings;
pub use mcp_desktop::close as close_programs;
pub mod chat_said;
mod mcp_frames;
pub mod mcp_grants;
pub mod mcp_household;
pub mod mcp_oauth;
pub mod mcp_oauth_protocol;
mod mcp_oauth_tokens;
mod mcp_questions;
mod mcp_receipts;
mod mcp_schema;
mod mcp_sessions;
pub mod mcp_tasks;
mod mcp_transport;
pub mod mcp_vault;
mod media_catalog;
pub mod meeting_recording;
pub mod meeting_script; // chat_said: the text of voice messages
pub use meeting_script::{closing as close_meetings, resumed as resume_meetings};
pub mod engine_program; // the engine's program, fetched where the images come without it
pub mod memory_cache;
mod memory_encoder; // encoder
pub mod memory_install; // encoder
mod memory_lifecycle;
mod memory_model;
pub mod memory_preferences;
mod memory_proposals;
pub mod memory_retrieval;
pub mod memory_sources;
pub mod memory_support;
pub mod memory_sync;
mod memory_tool;
pub mod mobile_events;
pub mod note_assets;
pub mod note_capture;
mod note_checklist;
pub mod note_create;
mod note_merge;
pub mod note_tags;
mod note_tool;
pub mod notes;
pub mod pdf_codec;
pub mod persona;
pub mod photo_albums;
mod photo_analysis_publish;
pub mod photo_capture;
pub mod photo_catalog;
pub mod photo_codec;
pub mod photo_history;
pub mod photo_import;
mod photo_import_copy;
pub mod photo_import_job;
pub mod photo_locked;
pub mod photo_media;
pub mod photo_places;
pub mod photo_producer;
pub mod photo_publish;
mod photo_recipe;
mod photo_search;
pub mod photo_submit;
mod photo_vector;
pub mod project_chat;
pub mod project_code;
pub mod project_collections;
pub mod project_edit;
pub mod project_items;
pub mod project_links;
pub mod project_questions;
pub mod project_source;
pub mod project_sources;
pub mod project_tasks;
pub mod proposal_api;
pub mod queue;
pub mod reader_marks;
pub mod routine_jobs;
pub mod speakers;
pub mod task_access;
pub mod task_api;
pub mod task_approvals;
pub mod task_control;
pub mod task_create;
pub mod task_read;
pub mod task_sources;
pub mod telemetry;
pub mod text_languages;
mod tls_pin;
pub mod tool;
pub mod tool_approval;
pub mod tool_contract;
pub mod translate;
// vault: native Vault and storage APIs
pub mod vault_sync;
// vault2: one-use Vault consent execution and Vault agent tools; storage administration and setup assistant
pub mod storage_admin;
pub mod vault_use;

pub mod project_item_edit;

pub mod acts;
mod acts_house;
mod acts_mail;
mod acts_tool;
mod news;

pub mod notification_delivery;
pub mod notification_preferences;
mod notification_sources;
mod notification_tool;
pub mod notifications;
mod passwords;
pub mod project_reminders;
pub mod routine_clock;
pub mod routine_events;
pub mod routines;
mod subtask;
pub mod wake;

pub mod project_file_updates;

pub mod search; // one search for all apps
pub mod service_access;
pub mod service_calls;
pub mod service_client; // one call of a tool of a connected service, for the apps and the house
#[cfg(debug_assertions)]
pub use service_client::seam as service_call_seam;
pub mod service_config;
mod service_jobs;
mod service_login; // the sign-in of a service that wants one before a call
pub mod service_origins;
pub mod service_questions; // a connected service asks in the middle of an app's call

pub mod project_output;
mod project_output_data;
mod project_output_media;
mod project_output_render;
pub mod project_outputs;

mod conversation_context;
pub mod conversation_read;
mod database_budget;
pub mod desktop_artifact;
pub mod own_model;
mod project_tool;
pub mod proposal_decision;
pub mod proposal_sources;
pub mod provider;
pub mod provider_models;
pub mod service_decision;
pub mod token_usage;
mod torn_answer;

pub mod tool_host;
mod tool_proxy;

pub mod task_context;

mod process_group;

pub mod purge;
pub mod push_background;
pub mod push_provider;
mod taskexec; // taskexec: native lumen.execute body
#[cfg(debug_assertions)]
pub use taskexec::dispatch_seam as tool_dispatch_seam;
pub mod taskexec_context; // taskexec: model context of a running task
mod taskexec_engine; // taskexec: engine orchestration of one model run
mod taskexec_inbox; // taskexec: native lumen.inbox.process body
mod taskexec_later; // taskexec: a run waits for a model provider that takes no request for now
pub mod taskexec_resume; // taskexec: a run continues in its engine session
mod taskexec_said; // taskexec: what the person writes while a run works
pub mod web_push;
pub mod worker; // worker: native job owner

// assistant-tools
pub mod assistant_activity;
// devices
pub mod devices_registry;
// devices2
mod code_tools; // r24: Code automation tools of the assistant and paired MCP
pub mod coderun;
use lumen_computer_files as computer_files; // one shared implementation for both computers
mod computer_browser; // the browser she operates herself on Lumen's computer
pub mod device_actions;
pub mod device_management;
mod file_transfer; // a file from one of the person's places to another
mod inbox_tools;
mod media_tools; // r24: Audio Studio tools of the assistant
pub mod migrate; // r24: native schema migrations and first-start files
mod ops_tools;
pub mod outflow;
pub mod own_computer; // Lumen's own computer on the Server: its service and its tools
mod service_tool; // the tools of the services a person handed to a task
mod taskexec_audio; // r24: local speech recognition and synthesis of a task
mod taskexec_device; // r24: phone grants of a running task
mod taskexec_pdf; // r24: the model exchange of a Compose PDF job
mod taskexec_photo; // r24: photo previews, edits, text recognition, analysis and imports
mod taskexec_routine; // r24: the saved routine of a run, held until its publication
pub mod tool_dispatch; // r24: task-bound tool dispatcher of the native worker
mod tool_lazy; // tools a run loads when it needs them (`lumen_tool_describe`, `lumen_tool_call`)
mod tool_remote; // r24: remote MCP connections of a native task run
pub mod waiting; // a bounded line before password checks and file transfers
mod web_tools; // r24: public web reader, search and weather tools // r24: host, app, device and backup tools of the assistant // r24: Inbox read tools of the assistant // code-runtime: the project runtime service
