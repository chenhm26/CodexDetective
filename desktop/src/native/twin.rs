//! GTK activity list attached to the Linux readout. Session data comes from the dashboard.
use super::{Event, Proxy};
use anyhow::{Context, Result};
use gtk::{gdk::keys::constants as key, glib, prelude::*};
use serde_json::Value;
use std::time::{Duration, Instant};

pub fn style(parent: &gtk::Window) -> Result<()> {
    let css = gtk::CssProvider::new();
    css.load_from_data(
        br#"
        #twin, #twin viewport { background: #252528; color: #f4f4f6; }
        #twin button { background: transparent; box-shadow:none; border:0; border-radius:6px;
            color:#f4f4f6; text-shadow:none; min-height:28px; padding:0 8px; font-size:14px; }
        #twin button:hover, #twin button:active { background:#414149; }
        #twin button:focus { background:#195998; outline-color:#9cc9ff; }
        #twin .group { color:#c2c2ca; padding-left:8px; font-size:13px; font-weight:bold; }
        #twin .rate { color:#b8dcff; font-weight:bold; }
    "#,
    )?;
    gtk::StyleContext::add_provider_for_screen(
        &parent.display().default_screen(),
        &css,
        gtk::STYLE_PROVIDER_PRIORITY_APPLICATION,
    );
    Ok(())
}

#[derive(serde::Deserialize)]
struct Snapshot {
    empty: String,
    groups: Vec<Group>,
}
#[derive(serde::Deserialize)]
struct Group {
    name: String,
    rows: Vec<Session>,
}
#[derive(serde::Deserialize)]
struct Session {
    key: String,
    label: String,
    speed: String,
}

#[derive(Debug, Eq, PartialEq, Hash)]
enum Key {
    Group(String),
    Session(String),
    Empty,
}

struct Line {
    key: Key,
    title: String,
    speed: String,
}

fn lines(data: &Value) -> Result<Vec<Line>> {
    let snapshot: Snapshot = serde::Deserialize::deserialize(data)?;
    let mut lines = Vec::new();
    for group in snapshot.groups.into_iter().filter(|g| !g.rows.is_empty()) {
        lines.push(Line {
            key: Key::Group(group.name.clone()),
            title: group.name,
            speed: String::new(),
        });
        for row in group.rows {
            lines.push(Line {
                key: Key::Session(row.key),
                title: row.label,
                speed: row.speed,
            });
        }
    }
    if lines.is_empty() {
        lines.push(Line {
            key: Key::Empty,
            title: snapshot.empty,
            speed: String::new(),
        });
    }
    Ok(lines)
}

struct Item {
    widget: gtk::Widget,
    title: gtk::Label,
    rate: Option<gtk::Label>,
}
impl Item {
    fn new(key: &Key, proxy: &Proxy) -> Self {
        let title = gtk::Label::new(None);
        title.set_xalign(0.);
        title.set_single_line_mode(true);
        title.set_ellipsize(gtk::pango::EllipsizeMode::End);
        title.set_max_width_chars(1);
        let Key::Session(id) = key else {
            if *key == Key::Empty {
                title.set_size_request(-1, 44);
                title.set_xalign(0.5);
            } else {
                title.style_context().add_class("group");
                title.set_size_request(-1, 24);
            }
            return Self {
                widget: title.clone().upcast(),
                title,
                rate: None,
            };
        };
        let row = gtk::Button::new();
        let line = gtk::Box::new(gtk::Orientation::Horizontal, 8);
        let rate = gtk::Label::new(None);
        rate.style_context().add_class("rate");
        line.pack_start(&title, true, true, 0);
        line.pack_end(&rate, false, false, 0);
        row.add(&line);
        let send = proxy.clone();
        let id = id.clone();
        row.connect_clicked(move |_| {
            let _ = send.send_event(Event::Choice(Some(id.clone()), true));
        });
        Self {
            widget: row.upcast(),
            title,
            rate: Some(rate),
        }
    }
}

pub struct Panel {
    pub win: gtk::Window,
    pub tooltip: bool,
    list: gtk::Box,
    scroll: gtk::ScrolledWindow,
    items: std::collections::HashMap<Key, Item>,
    proxy: Proxy,
    area: gtk::gdk::Rectangle,
    owner: gtk::Window,
}

fn bounds(
    area: gtk::gdk::Rectangle,
    face: (i32, i32, i32, i32),
    natural: i32,
) -> (i32, i32, i32, i32) {
    let (x, y, fw, fh) = face;
    let w = ((area.width() - fw) / 2).clamp(1, 360);
    let h = natural.min(380).min(area.height());
    let px = if x + fw + w <= area.x() + area.width() {
        x + fw
    } else {
        x - w
    };
    let py = (y + (fh - h) / 2).clamp(area.y(), area.y() + area.height() - h);
    (px, py, w, h)
}

fn placement(area: gtk::gdk::Rectangle, owner: &gtk::Window, height: i32) -> (i32, i32, i32, i32) {
    let (x, y) = owner.position();
    let (fw, fh) = owner.size();
    bounds(area, (x, y, fw, fh), height)
}

fn clip(menu: &gtk::Window, w: i32, h: i32) {
    let mut cuts = vec![];
    for j in 0..h {
        let d = (13 - j.min(h - 1 - j)).max(0) as f64;
        let inset = (13 - (169. - d * d).sqrt().round() as i32).min((w - 1) / 2);
        cuts.push(gtk::cairo::RectangleInt::new(inset, j, w - 2 * inset, 1));
    }
    let clip = gtk::cairo::Region::create_rectangles(&cuts);
    menu.shape_combine_region(Some(&clip));
    menu.input_shape_combine_region(Some(&clip));
}

fn buttons(list: &gtk::Box) -> Vec<gtk::Button> {
    list.children()
        .into_iter()
        .filter_map(|child| child.downcast().ok())
        .collect()
}

impl Panel {
    pub fn update(&mut self, data: &Value) -> Result<()> {
        let next = lines(data)?;
        let before = self.list.children();
        let mut old = std::mem::take(&mut self.items);
        let mut changed = false;
        // Reuse widgets by session identity, including when the sorted order changes.
        for (index, line) in next.into_iter().enumerate() {
            let item = old.remove(&line.key).unwrap_or_else(|| {
                let item = Item::new(&line.key, &self.proxy);
                self.list.add(&item.widget);
                item.widget.show_all();
                item
            });
            if item.title.text() != line.title.as_str() {
                item.title.set_text(&line.title)
            }
            if let Some(rate) = &item.rate
                && rate.text() != line.speed.as_str()
            {
                rate.set_text(&line.speed)
            }
            changed |= before.get(index) != Some(&item.widget);
            if changed {
                self.list.reorder_child(&item.widget, index as i32);
            }
            self.items.insert(line.key, item);
        }
        let lost_focus = old.values().any(|v| v.widget.has_focus());
        for item in old.values() {
            self.list.remove(&item.widget)
        }
        if lost_focus && let Some(first) = buttons(&self.list).first() {
            first.grab_focus()
        }
        let (x, y, w, h) = placement(self.area, &self.owner, self.list.preferred_size().1.height);
        if self.scroll.size_request() != (w, h) {
            self.scroll.set_size_request(w, h);
            self.win.resize(w, h);
            clip(&self.win, w, h);
            self.win.move_(x, y);
        }
        Ok(())
    }
}

pub fn open(parent: &gtk::Window, proxy: &Proxy, data: &Value, tooltip: bool) -> Result<Panel> {
    let keyboard = data["keyboard"] == true;
    let display = parent.display();
    let area = display
        .monitor_at_window(&parent.window().context("无主窗")?)
        .context("无显示器")?
        .workarea();
    let menu = gtk::Window::new(gtk::WindowType::Toplevel);
    menu.set_widget_name("twin");
    menu.set_title("CDT Activity");
    menu.set_transient_for(Some(parent));
    menu.set_destroy_with_parent(true);
    menu.set_decorated(false);
    menu.set_resizable(false);
    menu.set_skip_taskbar_hint(true);
    menu.set_skip_pager_hint(true);
    menu.set_type_hint(gtk::gdk::WindowTypeHint::Utility);
    menu.set_accept_focus(keyboard);
    menu.set_focus_on_map(keyboard);
    let list = gtk::Box::new(gtk::Orientation::Vertical, 0);
    list.set_border_width(10);
    let scroll = gtk::ScrolledWindow::new(gtk::Adjustment::NONE, gtk::Adjustment::NONE);
    scroll.set_policy(gtk::PolicyType::Never, gtk::PolicyType::Automatic);
    scroll.set_overlay_scrolling(false);
    scroll.add(&list);
    list.set_focus_vadjustment(&scroll.vadjustment());
    menu.add(&scroll);
    scroll.show_all();
    let mut panel = Panel {
        win: menu.clone(),
        tooltip,
        list: list.clone(),
        scroll,
        items: Default::default(),
        proxy: proxy.clone(),
        area,
        owner: parent.clone(),
    };
    panel.update(data)?;
    menu.show_all();
    if keyboard {
        menu.present();
        menu.set_focus_visible(true);
        if let Some(first) = buttons(&list).first() {
            first.grab_focus()
        }
    }
    let send = proxy.clone();
    menu.connect_key_press_event(move |_, e| {
        let buttons = buttons(&list);
        let i = buttons.iter().position(|b| b.has_focus()).unwrap_or(0);
        let n = buttons.len();
        match e.keyval() {
            key::Escape => {
                let _ = send.send_event(Event::Choice(None, true));
            }
            _ if n == 0 => return glib::Propagation::Proceed,
            key::End => buttons[n - 1].grab_focus(),
            key::Home => buttons[0].grab_focus(),
            key::Up => buttons[(i + n - 1) % n].grab_focus(),
            key::Down => buttons[(i + 1) % n].grab_focus(),
            _ => return glib::Propagation::Proceed,
        }
        glib::Propagation::Stop
    });
    {
        let pointer = display
            .default_seat()
            .and_then(|s| s.pointer())
            .context("无指针")?;
        let owner = parent.clone();
        let weak = menu.downgrade();
        let mut last = Instant::now();
        let send = proxy.clone();
        glib::timeout_add_local(Duration::from_millis(18), move || {
            let Some(view) = weak.upgrade().filter(|v| v.is_visible()) else {
                return glib::ControlFlow::Break;
            };
            let (x, y) = owner.position();
            let (fw, fh) = owner.size();
            let (w, h) = view.size();
            let (px, py, _, _) = bounds(area, (x, y, fw, fh), h);
            if view.position() != (px, py) {
                view.move_(px, py);
            }
            if keyboard {
                return glib::ControlFlow::Continue;
            }
            let (_, u, v) = pointer.position();
            let inside = |a, b, c, d| u >= a && v >= b && u < a + c && v < b + d;
            if inside(x, y, fw, fh) || inside(px, py, w, h) {
                last = Instant::now();
            } else if last.elapsed() >= Duration::from_millis(240) {
                view.hide();
                let _ = send.send_event(Event::Choice(None, false));
                return glib::ControlFlow::Break;
            }
            glib::ControlFlow::Continue
        });
    }
    Ok(panel)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn empty_uses_current_activity_status_instead_of_a_selectable_row() {
        for message in [
            "暂无活动会话",
            "正在读取活动会话…",
            "已断开，等待重连",
            "本机暂无活动会话",
        ] {
            let v = lines(&json!({"empty":message,"groups":[]})).unwrap();
            assert_eq!(v.len(), 1);
            assert_eq!(v[0].key, Key::Empty);
            assert_eq!(v[0].title, message);
        }
    }

    #[test]
    fn changing_sessions_keep_the_current_group_order_labels_and_speed() {
        let row = |id: &str, speed: &str| json!({"label":"同一标题","speed":speed,"key":id});
        let sample =
            |ids: Vec<Value>| json!({"groups":[{"name":"项目","rows":ids}],"empty":"暂无活动会话"});
        for ids in [
            vec!["a", "b"],
            vec!["c", "a", "b"],
            vec!["b", "a"],
            vec!["b"],
        ] {
            let now = lines(&sample(ids.iter().map(|id| row(id, "等待确认")).collect())).unwrap();
            assert_eq!(now[0].key, Key::Group("项目".into()));
            assert_eq!(now.len(), ids.len() + 1);
            for (line, id) in now[1..].iter().zip(ids) {
                assert_eq!(line.key, Key::Session(id.to_owned()));
            }
            assert!(
                now[1..]
                    .iter()
                    .all(|line| line.speed == "等待确认" && line.title == "同一标题")
            );
        }
    }
    #[test]
    fn long_lists_keep_every_session_and_limit_only_the_viewport() {
        let rows: Vec<_> = (0..36)
            .map(|n| json!({"key":n.to_string(),"speed":"100.0 tok/s","label":format!("会话 {n}")}))
            .collect();
        let entries =
            lines(&json!({"empty":"暂无活动会话","groups":[{"name":"项目","rows":rows}]})).unwrap();
        assert_eq!(entries.len(), 37);
        assert_eq!(entries.last().unwrap().key, Key::Session("35".into()));
        let area = gtk::gdk::Rectangle::new(0, 0, 1440, 1000);
        assert_eq!(
            bounds(area, (1142, 818, 280, 116), 1100),
            (782, 620, 360, 380)
        );
        assert_eq!(bounds(area, (18, 22, 280, 116), 1100), (298, 0, 360, 380));
        assert_eq!(
            bounds(area, (1142, 818, 280, 116), 372),
            (782, 628, 360, 372)
        );
    }
    #[test]
    fn invalid_snapshot_is_rejected_before_the_visible_list_changes() {
        assert!(
            lines(&json!({"empty":"","groups":[{"name":"x","rows":[{"speed":"2"}]}]})).is_err()
        );
    }
}
