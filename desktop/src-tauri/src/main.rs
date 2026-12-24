#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use axum::{extract::{DefaultBodyLimit, State}, http::{HeaderMap, StatusCode}, routing::post, Json, Router};
use rand::{distr::Alphanumeric, Rng};
use serde::{Deserialize, Serialize};
use std::{collections::HashSet, sync::{Arc, Mutex}};

const ADDRESS: &str = "127.0.0.1:37652";
const ORIGIN: &str = "chrome-extension://dbbepijanalmelbkdmhdhjcacoanllcf";

#[derive(Clone, Serialize, Deserialize)]
struct Slot {
    day: u8,
    start: u8,
    end: u8,
    weeks: Vec<u8>,
    room: String,
}

#[derive(Clone, Serialize, Deserialize)]
struct Course {
    id: String,
    name: String,
    no: String,
    teacher: String,
    credits: String,
    slots: Vec<Slot>,
    taken: Option<u32>,
    capacity: Option<u32>,
}

#[derive(Clone, Serialize, Deserialize)]
struct Catalog {
    profile: String,
    courses: Vec<Course>,
}

fn valid_id(value: &str) -> bool {
    (1..=20).contains(&value.len()) && value.bytes().all(|c| c.is_ascii_digit())
}

impl Catalog {
    fn valid(&self) -> bool {
        let mut ids = HashSet::new();
        valid_id(&self.profile) && (1..=20000).contains(&self.courses.len())
            && self.courses.iter().all(|c| {
                valid_id(&c.id) && ids.insert(&c.id) && !c.name.trim().is_empty()
                    && c.slots.iter().all(|s| {
                        (1..=7).contains(&s.day) && s.start > 0 && s.start <= s.end && s.end <= 13
                    })
            })
    }
}

#[derive(Default, Clone, Serialize)]
struct Desk {
    code: String,
    revision: u64,
    catalog: Option<Catalog>,
    selected: Vec<String>,
}

type Shared = Arc<Mutex<Desk>>;

#[derive(Deserialize)]
struct Request {
    code: String,
    catalog: Option<Catalog>,
    profile: String,
}

async fn exchange(
    State(state): State<Shared>,
    headers: HeaderMap,
    Json(request): Json<Request>,
) -> Result<Json<Vec<Course>>, StatusCode> {
    if !headers.get("origin").is_some_and(|v| v == ORIGIN)
        || !headers.get("host").is_some_and(|v| v == ADDRESS)
    {
        return Err(StatusCode::FORBIDDEN);
    }
    let mut desk = state.lock().unwrap();
    if request.code != desk.code {
        return Err(StatusCode::UNAUTHORIZED);
    }
    if let Some(catalog) = request.catalog {
        if !catalog.valid() || request.profile != catalog.profile {
            return Err(StatusCode::BAD_REQUEST);
        }
        if desk.catalog.as_ref().is_some_and(|old| old.profile == catalog.profile) {
            let ids: HashSet<_> = catalog.courses.iter().map(|c| &c.id).collect();
            desk.selected.retain(|id| ids.contains(id));
        } else {
            desk.selected.clear();
        }
        desk.catalog = Some(catalog);
        desk.revision += 1;
    }
    let catalog = desk.catalog.as_ref().ok_or(StatusCode::CONFLICT)?;
    if request.profile != catalog.profile {
        return Err(StatusCode::CONFLICT);
    }
    Ok(Json(catalog.courses.iter().filter(|c| desk.selected.contains(&c.id)).cloned().collect()))
}

#[tauri::command]
fn snapshot(state: tauri::State<Shared>, revision: Option<u64>) -> Option<Desk> {
    let desk = state.lock().unwrap();
    (revision != Some(desk.revision)).then(|| desk.clone())
}

#[tauri::command]
fn select(state: tauri::State<Shared>, revision: u64, ids: Vec<String>) -> Result<(), String> {
    let mut desk = state.lock().unwrap();
    if desk.revision != revision {
        return Err("批次有更新，请重试".into());
    }
    let catalog = desk.catalog.as_ref().ok_or("请先同步课程")?;
    if ids.len() > 60 || !ids.iter().all(|id| catalog.courses.iter().any(|c| c.id == *id)) {
        return Err("预选清单无效或超过 60 门".into());
    }
    desk.selected = ids;
    Ok(())
}

fn main() {
    let listener = std::net::TcpListener::bind(ADDRESS);
    let mut desk = Desk::default();
    if listener.is_ok() {
        desk.code = rand::rng().sample_iter(Alphanumeric).map(char::from)
            .filter(|c| !"0OoIl1".contains(*c)).take(8).collect();
    }
    let state = Arc::new(Mutex::new(desk));
    if let Ok(listener) = listener {
        listener.set_nonblocking(true).unwrap();
        let api = Router::new()
            .route("/exchange", post(exchange))
            .layer(DefaultBodyLimit::max(16 * 1024 * 1024))
            .with_state(state.clone());
        tauri::async_runtime::spawn(async move {
            let listener = tokio::net::TcpListener::from_std(listener).unwrap();
            axum::serve(listener, api).await.unwrap();
        });
    }
    tauri::Builder::default()
        .manage(state)
        .invoke_handler(tauri::generate_handler![snapshot, select])
        .run(tauri::generate_context!())
        .expect("无法启动 SHIEP 选课助手");
}
