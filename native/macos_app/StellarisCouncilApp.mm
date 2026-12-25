// Stellaris Council — Native macOS Desktop Application (WKWebView wrapper)
//
// Starts (or attaches to) the local Python Web Console (127.0.0.1), keeps full
// macOS Edit/Game/View menus, supports Cmd+C/V/A in web inputs, and cleanly
// stops its spawned server on Quit.

#import <Cocoa/Cocoa.h>
#import <WebKit/WebKit.h>

#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

@interface AppDelegate : NSObject <NSApplicationDelegate, WKNavigationDelegate>
@property (strong) NSWindow* window;
@property (strong) WKWebView* webView;
@property (strong) NSTask* serverTask;
@property (assign) int port;
@property (strong) NSString* repoRoot;
@end

static BOOL IsPortOpen(int port) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return NO;
    struct sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(static_cast<uint16_t>(port));
    addr.sin_addr.s_addr = inet_addr("127.0.0.1");
    int res = connect(fd, reinterpret_cast<struct sockaddr*>(&addr), sizeof(addr));
    close(fd);
    return res == 0;
}

static BOOL IsUpdatedCouncilRunning(int port) {
    if (!IsPortOpen(port)) return NO;
    NSURL* url = [NSURL URLWithString:[NSString stringWithFormat:@"http://127.0.0.1:%d/api/process", port]];
    NSURLRequest* req = [NSURLRequest requestWithURL:url cachePolicy:NSURLRequestReloadIgnoringLocalCacheData timeoutInterval:1.0];
    dispatch_semaphore_t sem = dispatch_semaphore_create(0);
    __block BOOL ok = NO;
    NSURLSessionDataTask* task = [[NSURLSession sharedSession] dataTaskWithRequest:req completionHandler:^(NSData* data, NSURLResponse* response, NSError* error) {
        if (!error && data) {
            NSHTTPURLResponse* http = (NSHTTPURLResponse*)response;
            if (http.statusCode == 200) {
                NSDictionary* json = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
                if ([json isKindOfClass:[NSDictionary class]] && json[@"diagnosis"] != nil) {
                    ok = YES;
                }
            }
        }
        dispatch_semaphore_signal(sem);
    }];
    [task resume];
    dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(1.5 * NSEC_PER_SEC)));
    return ok;
}

@implementation AppDelegate

- (NSString*)resolveRepoRoot {
    NSString* bundlePath = [[NSBundle mainBundle] bundlePath];
    // Expected layout: <repo>/Stellaris Council.app
    NSString* parent = [bundlePath stringByDeletingLastPathComponent];
    NSString* marker = [parent stringByAppendingPathComponent:@"src/stellaris_council/web_ui.py"];
    if ([[NSFileManager defaultManager] fileExistsAtPath:marker]) {
        return parent;
    }
    return @"/Users/yuyuetao/Documents/game/stellaris-council";
}

- (void)setupMenus {
    NSMenu* mainMenu = [[NSMenu alloc] init];

    // App menu
    NSMenuItem* appItem = [[NSMenuItem alloc] init];
    NSMenu* appMenu = [[NSMenu alloc] initWithTitle:@"Stellaris Council"];
    [appMenu addItemWithTitle:@"关于 Stellaris Council" action:@selector(orderFrontStandardAboutPanel:) keyEquivalent:@""];
    [appMenu addItem:[NSMenuItem separatorItem]];
    [appMenu addItemWithTitle:@"退出 Stellaris Council" action:@selector(terminate:) keyEquivalent:@"q"];
    [appItem setSubmenu:appMenu];
    [mainMenu addItem:appItem];

    // Game menu
    NSMenuItem* gameItem = [[NSMenuItem alloc] init];
    NSMenu* gameMenu = [[NSMenu alloc] initWithTitle:@"游戏"];
    NSMenuItem* openLauncher = [[NSMenuItem alloc] initWithTitle:@"打开 Paradox 启动器（挂载注入）" action:@selector(openParadoxLauncher:) keyEquivalent:@"l"];
    openLauncher.target = self;
    [gameMenu addItem:openLauncher];
    NSMenuItem* syncSnap = [[NSMenuItem alloc] initWithTitle:@"同步最新存档快照" action:@selector(syncSnapshot:) keyEquivalent:@"s"];
    syncSnap.target = self;
    [gameMenu addItem:syncSnap];
    [gameItem setSubmenu:gameMenu];
    [mainMenu addItem:gameItem];

    // Edit menu (essential for Cmd+C/V/X/A inside WKWebView inputs)
    NSMenuItem* editItem = [[NSMenuItem alloc] init];
    NSMenu* editMenu = [[NSMenu alloc] initWithTitle:@"编辑"];
    [editMenu addItemWithTitle:@"撤销" action:@selector(undo:) keyEquivalent:@"z"];
    [editMenu addItemWithTitle:@"重做" action:@selector(redo:) keyEquivalent:@"Z"];
    [editMenu addItem:[NSMenuItem separatorItem]];
    [editMenu addItemWithTitle:@"剪切" action:@selector(cut:) keyEquivalent:@"x"];
    [editMenu addItemWithTitle:@"拷贝" action:@selector(copy:) keyEquivalent:@"c"];
    [editMenu addItemWithTitle:@"粘贴" action:@selector(paste:) keyEquivalent:@"v"];
    [editMenu addItemWithTitle:@"全选" action:@selector(selectAll:) keyEquivalent:@"a"];
    [editItem setSubmenu:editMenu];
    [mainMenu addItem:editItem];

    // View menu
    NSMenuItem* viewItem = [[NSMenuItem alloc] init];
    NSMenu* viewMenu = [[NSMenu alloc] initWithTitle:@"视图"];
    NSMenuItem* reloadItem = [[NSMenuItem alloc] initWithTitle:@"重新加载控制台" action:@selector(reloadWebView:) keyEquivalent:@"r"];
    reloadItem.target = self;
    [viewMenu addItem:reloadItem];
    [viewItem setSubmenu:viewMenu];
    [mainMenu addItem:viewItem];

    [NSApp setMainMenu:mainMenu];
}

- (void)openParadoxLauncher:(id)sender {
    (void)sender;
    [self.webView evaluateJavaScript:@"if (window._openLauncher) window._openLauncher();" completionHandler:nil];
}

- (void)syncSnapshot:(id)sender {
    (void)sender;
    [self.webView evaluateJavaScript:@"document.getElementById('btnSync')?.click();" completionHandler:nil];
}

- (void)reloadWebView:(id)sender {
    (void)sender;
    [self.webView reload];
}

- (int)startOrAttachBackend {
    // Reuse an already-running updated server if present
    for (int candidate = 8765; candidate <= 8775; ++candidate) {
        if (IsUpdatedCouncilRunning(candidate)) {
            return candidate;
        }
    }
    // Otherwise pick the first free port starting at 8765
    int chosen = 8765;
    while (chosen <= 8790 && IsPortOpen(chosen)) {
        ++chosen;
    }

    NSTask* task = [[NSTask alloc] init];
    task.launchPath = @"/usr/bin/python3";
    task.arguments = @[ @"-m", @"stellaris_council", @"ui", @"--port", [NSString stringWithFormat:@"%d", chosen] ];
    task.currentDirectoryPath = self.repoRoot;
    NSMutableDictionary* env = [[[NSProcessInfo processInfo] environment] mutableCopy];
    env[@"PYTHONPATH"] = [self.repoRoot stringByAppendingPathComponent:@"src"];
    task.environment = env;
    task.standardOutput = [NSFileHandle fileHandleWithNullDevice];
    task.standardError = [NSFileHandle fileHandleWithNullDevice];
    NSError* err = nil;
    if ([task launchAndReturnError:&err]) {
        self.serverTask = task;
    }
    for (int i = 0; i < 40; ++i) {
        if (IsPortOpen(chosen)) break;
        usleep(100000);
    }
    return chosen;
}

- (void)applicationDidFinishLaunching:(NSNotification*)notification {
    (void)notification;
    self.repoRoot = [self resolveRepoRoot];
    [self setupMenus];
    self.port = [self startOrAttachBackend];

    NSRect frame = NSMakeRect(0, 0, 1380, 860);
    self.window = [[NSWindow alloc]
        initWithContentRect:frame
                  styleMask:(NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskResizable)
                    backing:NSBackingStoreBuffered
                      defer:NO];
    self.window.title = [NSString stringWithFormat:@"Stellaris Council — 帝国议会与 Paradox 启动台 (:%d)", self.port];
    [self.window center];

    WKWebViewConfiguration* config = [[WKWebViewConfiguration alloc] init];
    self.webView = [[WKWebView alloc] initWithFrame:frame configuration:config];
    self.webView.navigationDelegate = self;
    self.window.contentView = self.webView;

    NSURL* url = [NSURL URLWithString:[NSString stringWithFormat:@"http://127.0.0.1:%d/", self.port]];
    [self.webView loadRequest:[NSURLRequest requestWithURL:url]];
    [self.window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
}

- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication*)sender {
    (void)sender;
    return YES;
}

- (void)applicationWillTerminate:(NSNotification*)notification {
    (void)notification;
    if (self.serverTask && [self.serverTask isRunning]) {
        [self.serverTask terminate];
        [self.serverTask waitUntilExit];
    }
}

@end

int main(int argc, const char* argv[]) {
    (void)argc;
    (void)argv;
    @autoreleasepool {
        NSApplication* app = [NSApplication sharedApplication];
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        AppDelegate* delegate = [[AppDelegate alloc] init];
        app.delegate = delegate;
        [app run];
    }
    return 0;
}
