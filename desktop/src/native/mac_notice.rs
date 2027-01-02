//! Use the bundle's system notification center. Delegate callbacks only enqueue UI work.
use super::{Event, Proxy};
use block2::{DynBlock, RcBlock};
use objc2::{
    AnyThread, DefinedClass, define_class, msg_send,
    rc::Retained,
    runtime::{Bool, ProtocolObject},
};
use objc2_foundation::{NSError, NSObject, NSObjectProtocol, NSString};
use objc2_user_notifications::{
    UNAuthorizationOptions, UNMutableNotificationContent, UNNotification,
    UNNotificationPresentationOptions, UNNotificationRequest, UNNotificationResponse,
    UNUserNotificationCenter, UNUserNotificationCenterDelegate,
};
use serde_json::json;
struct State {
    proxy: Proxy,
}

define_class!(
    #[unsafe(super(NSObject))]
    #[name = "CodexDetectiveNotificationDelegate"]
    #[ivars=State]
    struct Delegate;
    unsafe impl NSObjectProtocol for Delegate {}
    unsafe impl UNUserNotificationCenterDelegate for Delegate {
        #[unsafe(method(userNotificationCenter:willPresentNotification:withCompletionHandler:))]
        fn present(
            &self,
            _center: &UNUserNotificationCenter,
            _notification: &UNNotification,
            done: &DynBlock<dyn Fn(UNNotificationPresentationOptions)>,
        ) {
            done.call((
                UNNotificationPresentationOptions::Banner | UNNotificationPresentationOptions::List,
            ));
        }
        #[unsafe(method(userNotificationCenter:didReceiveNotificationResponse:withCompletionHandler:))]
        fn respond(
            &self,
            _center: &UNUserNotificationCenter,
            response: &UNNotificationResponse,
            done: &DynBlock<dyn Fn()>,
        ) {
            let update = response.notification().request().identifier().to_string() == "update";
            let _ = self.ivars().proxy.send_event(Event::Notice(update));
            done.call(());
        }
    }
);

pub struct Center {
    center: Retained<UNUserNotificationCenter>,
    delegate: Retained<Delegate>,
}
impl Center {
    pub fn new(proxy: Proxy, checking: bool) -> Option<Self> {
        if checking
            || !std::env::current_exe()
                .ok()?
                .ends_with("Contents/MacOS/CodexDetective")
        {
            return None;
        }
        let init = Delegate::alloc().set_ivars(State { proxy });
        // SAFETY: NSObject's initializer is called after every ivar has been populated.
        let delegate: Retained<Delegate> = unsafe { msg_send![super(init), init] };
        let center = UNUserNotificationCenter::currentNotificationCenter();
        center.setDelegate(Some(ProtocolObject::from_ref(&*delegate)));
        Some(Self { center, delegate })
    }
    pub fn authorize(&self) {
        let proxy = self.delegate.ivars().proxy.clone();
        let done = RcBlock::new(move |granted: Bool, err: *mut NSError| {
            if !granted.as_bool() || !err.is_null() {
                let _ = proxy.send_event(Event::NoticeDenied);
            }
        });
        self.center
            .requestAuthorizationWithOptions_completionHandler(
                UNAuthorizationOptions::Alert,
                &done,
            );
    }
    pub fn send(&self, kind: &str, title: &str, body: &str) {
        let content = UNMutableNotificationContent::new();
        content.setTitle(&NSString::from_str(title));
        content.setBody(&NSString::from_str(body));
        let req = UNNotificationRequest::requestWithIdentifier_content_trigger(
            &NSString::from_str(kind),
            &content,
            None,
        );
        let proxy = self.delegate.ivars().proxy.clone();
        let done = RcBlock::new(move |error: *mut NSError| {
            if !error.is_null() {
                let _ = proxy.send_event(Event::Reply {
                    local: false,
                    body: json!({"monitorError":"系统通知未发出。"}),
                });
            }
        });
        self.center
            .addNotificationRequest_withCompletionHandler(&req, Some(&done));
    }
}
impl Drop for Center {
    fn drop(&mut self) {
        self.center.setDelegate(None);
    }
}
