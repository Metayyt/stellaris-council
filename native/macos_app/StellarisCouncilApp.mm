// Stellaris Council — Native macOS Desktop Application (WKWebView + Speech.framework)
//
// Starts (or attaches to) the local Python Web Console (127.0.0.1), provides
// native macOS menus (Cmd+C/V/X/A/Q/L/S/R), bridges native macOS voice input
// (AVAudioEngine + SFSpeechRecognizer, preferring on-device recognition) into
// every web sub-window via WKScriptMessageHandler ("voiceInput"), bridges
// main/compact HUD window switching ("windowMode"), hosts an always-on-top
// floating NSPanel HUD (?compact=1), and stops its spawned server cleanly on Quit.

#import <AVFoundation/AVFoundation.h>
#import <Cocoa/Cocoa.h>
#import <Speech/Speech.h>
#import <WebKit/WebKit.h>

#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

@interface AppDelegate : NSObject <NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKScriptMessageHandler>
@property (strong) NSWindow* window;
@property (strong) WKWebView* webView;
@property (strong) NSPanel* compactPanel;
@property (strong) WKWebView* compactWebView;
@property (strong) NSTask* serverTask;
@property (assign) int port;
@property (strong) NSString* repoRoot;

// Native macOS speech recognition (continuous multi-segment accumulation)
@property (strong) AVAudioEngine* audioEngine;
@property (strong) SFSpeechRecognizer* speechRecognizer;
@property (strong) SFSpeechAudioBufferRecognitionRequest* recognitionRequest;
@property (strong) SFSpeechRecognitionTask* recognitionTask;
@property (copy) NSString* activeVoiceTargetId;
@property (copy) NSString* activeVoiceLocale;
@property (weak) WKWebView* activeVoiceWebView;
@property (strong) NSMutableString* committedVoiceText;
@property (copy) NSString* currentVoiceSegment;
@property (strong) NSTimer* voiceRotateTimer;
@property (assign) NSUInteger voiceSessionGen;
@property (assign) BOOL userWantsVoiceRecording;
@property (assign) BOOL isRecording;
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
    NSURL* url = [NSURL URLWithString:[NSString stringWithFormat:@"http://127.0.0.1:%d/api/schedule", port]];
    NSURLRequest* req = [NSURLRequest requestWithURL:url cachePolicy:NSURLRequestReloadIgnoringLocalCacheData timeoutInterval:1.0];
    dispatch_semaphore_t sem = dispatch_semaphore_create(0);
    __block BOOL ok = NO;
    NSURLSessionDataTask* task = [[NSURLSession sharedSession] dataTaskWithRequest:req completionHandler:^(NSData* data, NSURLResponse* response, NSError* error) {
        if (!error && data) {
            NSHTTPURLResponse* http = (NSHTTPURLResponse*)response;
            if (http.statusCode == 200) {
                NSDictionary* json = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
                if ([json isKindOfClass:[NSDictionary class]] && json[@"clock"] != nil) {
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
    NSString* parent = [bundlePath stringByDeletingLastPathComponent];
    NSString* marker = [parent stringByAppendingPathComponent:@"src/stellaris_council/web_ui.py"];
    if ([[NSFileManager defaultManager] fileExistsAtPath:marker]) {
        return parent;
    }
    return @"/Users/yuyuetao/Documents/game/stellaris-council";
}

- (void)emitVoiceEvent:(NSDictionary*)payload toWebView:(WKWebView*)targetWebView {
    NSData* data = [NSJSONSerialization dataWithJSONObject:payload options:0 error:nil];
    if (!data) return;
    NSString* json = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding];
    __weak WKWebView* weakTarget = targetWebView ?: self.activeVoiceWebView ?: self.webView;
    dispatch_async(dispatch_get_main_queue(), ^{
        WKWebView* dest = weakTarget ?: self.webView;
        if (!dest) return;
        NSString* js = [NSString stringWithFormat:@"if (window.__onNativeVoiceEvent) window.__onNativeVoiceEvent(%@);", json];
        [dest evaluateJavaScript:js completionHandler:nil];
    });
}

static BOOL IsAsciiWordChar(unichar ch) {
    return (ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9');
}

static void AppendSegmentCleanly(NSMutableString* target, NSString* segment) {
    NSString* trimmed = [segment stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
    if (trimmed.length == 0) return;
    if (target.length > 0) {
        unichar last = [target characterAtIndex:target.length - 1];
        unichar first = [trimmed characterAtIndex:0];
        if (IsAsciiWordChar(last) && IsAsciiWordChar(first)) {
            [target appendString:@" "];
        }
    }
    [target appendString:trimmed];
}

- (NSString*)combinedVoiceText {
    NSMutableString* out = [NSMutableString stringWithString:(self.committedVoiceText ?: @"")];
    if (self.currentVoiceSegment.length > 0) {
        AppendSegmentCleanly(out, self.currentVoiceSegment);
    }
    return [out copy];
}

- (void)commitCurrentVoiceSegment {
    if (!self.committedVoiceText) {
        self.committedVoiceText = [[NSMutableString alloc] init];
    }
    if (self.currentVoiceSegment.length > 0) {
        AppendSegmentCleanly(self.committedVoiceText, self.currentVoiceSegment);
        self.currentVoiceSegment = @"";
    }
}

- (void)invalidateVoiceTimer {
    if (self.voiceRotateTimer) {
        [self.voiceRotateTimer invalidate];
        self.voiceRotateTimer = nil;
    }
}

- (void)teardownRecognitionTaskOnly {
    [self invalidateVoiceTimer];
    if (self.recognitionRequest) {
        [self.recognitionRequest endAudio];
        self.recognitionRequest = nil;
    }
    if (self.recognitionTask) {
        [self.recognitionTask cancel];
        self.recognitionTask = nil;
    }
}

- (void)scheduleVoiceTaskRestartForGeneration:(NSUInteger)gen delay:(NSTimeInterval)delay {
    __weak AppDelegate* weakSelf = self;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(delay * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
        AppDelegate* strongSelf = weakSelf;
        if (!strongSelf || !strongSelf.userWantsVoiceRecording || strongSelf.voiceSessionGen != gen) {
            return;
        }
        [strongSelf startRecognitionTaskForGeneration:gen];
    });
}

- (void)startRecognitionTaskForGeneration:(NSUInteger)gen {
    if (!self.userWantsVoiceRecording || self.voiceSessionGen != gen || !self.speechRecognizer) {
        return;
    }
    [self teardownRecognitionTaskOnly];

    self.recognitionRequest = [[SFSpeechAudioBufferRecognitionRequest alloc] init];
    self.recognitionRequest.shouldReportPartialResults = YES;
    if (@available(macOS 13.0, *)) {
        if (self.speechRecognizer.supportsOnDeviceRecognition) {
            self.recognitionRequest.requiresOnDeviceRecognition = YES;
        }
    }

    // Proactively rotate before Apple's ~60s hard task limit while keeping audioEngine live.
    __weak AppDelegate* weakSelf = self;
    self.voiceRotateTimer = [NSTimer scheduledTimerWithTimeInterval:50.0 repeats:NO block:^(NSTimer* _Nonnull timer) {
        (void)timer;
        AppDelegate* strongSelf = weakSelf;
        if (!strongSelf || !strongSelf.userWantsVoiceRecording || strongSelf.voiceSessionGen != gen) {
            return;
        }
        [strongSelf commitCurrentVoiceSegment];
        [strongSelf emitVoiceEvent:@{
            @"type": @"partial",
            @"targetId": strongSelf.activeVoiceTargetId ?: @"",
            @"text": [strongSelf combinedVoiceText],
        } toWebView:strongSelf.activeVoiceWebView];
        [strongSelf teardownRecognitionTaskOnly];
        [strongSelf scheduleVoiceTaskRestartForGeneration:gen delay:0.06];
    }];

    self.recognitionTask = [self.speechRecognizer
        recognitionTaskWithRequest:self.recognitionRequest
                     resultHandler:^(SFSpeechRecognitionResult* result, NSError* error) {
        AppDelegate* strongSelf = weakSelf;
        if (!strongSelf || strongSelf.voiceSessionGen != gen || !strongSelf.userWantsVoiceRecording) {
            return;
        }
        NSString* tid = strongSelf.activeVoiceTargetId ?: @"";
        WKWebView* dest = strongSelf.activeVoiceWebView ?: strongSelf.webView;

        if (result) {
            NSString* seg = result.bestTranscription.formattedString ?: @"";
            NSString* prevSeg = strongSelf.currentVoiceSegment ?: @"";
            // Guard against macOS on-device silent segment reset mid-task.
            if (prevSeg.length >= 4 && seg.length > 0 && seg.length + 3 < prevSeg.length
                && ![prevSeg hasPrefix:seg] && ![seg hasPrefix:prevSeg]) {
                [strongSelf commitCurrentVoiceSegment];
            }
            strongSelf.currentVoiceSegment = seg;

            [strongSelf emitVoiceEvent:@{
                @"type": @"partial",
                @"targetId": tid,
                @"text": [strongSelf combinedVoiceText],
            } toWebView:dest];

            if (result.isFinal) {
                [strongSelf commitCurrentVoiceSegment];
                [strongSelf emitVoiceEvent:@{
                    @"type": @"partial",
                    @"targetId": tid,
                    @"text": [strongSelf combinedVoiceText],
                } toWebView:dest];
                [strongSelf teardownRecognitionTaskOnly];
                [strongSelf scheduleVoiceTaskRestartForGeneration:gen delay:0.06];
                return;
            }
        }

        if (error && strongSelf.userWantsVoiceRecording && strongSelf.voiceSessionGen == gen) {
            NSInteger code = error.code;
            BOOL isTransient = (code == 1110 || code == 203 || code == 216 || code == 1101 || code == 301);
            if (isTransient) {
                [strongSelf commitCurrentVoiceSegment];
                [strongSelf emitVoiceEvent:@{
                    @"type": @"partial",
                    @"targetId": tid,
                    @"text": [strongSelf combinedVoiceText],
                } toWebView:dest];
                [strongSelf teardownRecognitionTaskOnly];
                [strongSelf scheduleVoiceTaskRestartForGeneration:gen delay:0.12];
                return;
            }
            [strongSelf emitVoiceEvent:@{
                @"type": @"error",
                @"targetId": tid,
                @"error": error.localizedDescription ?: @"speech error",
            } toWebView:dest];
            [strongSelf stopNativeVoice];
        }
    }];
}

- (void)stopNativeVoice {
    NSString* tid = self.activeVoiceTargetId ?: @"";
    WKWebView* dest = self.activeVoiceWebView;
    BOOL wasRecording = self.isRecording || self.userWantsVoiceRecording;

    self.userWantsVoiceRecording = NO;
    self.voiceSessionGen += 1;
    [self commitCurrentVoiceSegment];
    NSString* finalText = [self.committedVoiceText copy] ?: @"";

    [self teardownRecognitionTaskOnly];
    if (self.audioEngine && self.audioEngine.isRunning) {
        [self.audioEngine stop];
        [self.audioEngine.inputNode removeTapOnBus:0];
    }

    self.isRecording = NO;
    self.activeVoiceTargetId = nil;
    self.activeVoiceLocale = nil;
    self.activeVoiceWebView = nil;
    self.currentVoiceSegment = @"";
    self.committedVoiceText = nil;

    if (wasRecording) {
        if (finalText.length > 0) {
            [self emitVoiceEvent:@{ @"type": @"final", @"targetId": tid, @"text": finalText } toWebView:dest];
        }
        [self emitVoiceEvent:@{ @"type": @"end", @"targetId": tid } toWebView:dest];
    }
}

- (void)beginRecognitionWithLocale:(NSString*)localeId
                          targetId:(NSString*)targetId
                       fromWebView:(WKWebView*)sourceWebView {
    [self stopNativeVoice];

    WKWebView* targetWebView = sourceWebView ?: self.webView;
    NSString* resolvedLocale = localeId.length > 0 ? localeId : @"zh-CN";
    NSLocale* locale = [NSLocale localeWithLocaleIdentifier:resolvedLocale];
    self.speechRecognizer = [[SFSpeechRecognizer alloc] initWithLocale:locale];
    if (!self.speechRecognizer || !self.speechRecognizer.available) {
        [self emitVoiceEvent:@{
            @"type": @"error",
            @"targetId": targetId ?: @"",
            @"error": [NSString stringWithFormat:@"语音识别服务暂不可用（locale=%@）", resolvedLocale],
        } toWebView:targetWebView];
        return;
    }

    if (!self.audioEngine) {
        self.audioEngine = [[AVAudioEngine alloc] init];
    }

    AVAudioInputNode* inputNode = self.audioEngine.inputNode;
    AVAudioFormat* format = [inputNode outputFormatForBus:0];
    if (format.sampleRate == 0 || format.channelCount == 0) {
        [self emitVoiceEvent:@{
            @"type": @"error",
            @"targetId": targetId ?: @"",
            @"error": @"未检测到可用麦克风输入设备，请检查系统声音设置。",
        } toWebView:targetWebView];
        return;
    }

    self.activeVoiceTargetId = targetId ?: @"";
    self.activeVoiceLocale = resolvedLocale;
    self.activeVoiceWebView = targetWebView;
    self.committedVoiceText = [[NSMutableString alloc] init];
    self.currentVoiceSegment = @"";
    self.userWantsVoiceRecording = YES;
    self.isRecording = YES;
    self.voiceSessionGen += 1;
    NSUInteger gen = self.voiceSessionGen;

    [self emitVoiceEvent:@{ @"type": @"start", @"targetId": self.activeVoiceTargetId } toWebView:targetWebView];

    [inputNode removeTapOnBus:0];
    __weak AppDelegate* weakSelf = self;
    [inputNode installTapOnBus:0
                    bufferSize:1024
                        format:format
                         block:^(AVAudioPCMBuffer* buffer, AVAudioTime* when) {
        (void)when;
        SFSpeechAudioBufferRecognitionRequest* req = weakSelf.recognitionRequest;
        if (req) {
            [req appendAudioPCMBuffer:buffer];
        }
    }];

    [self.audioEngine prepare];
    NSError* startErr = nil;
    if (![self.audioEngine startAndReturnError:&startErr]) {
        [self emitVoiceEvent:@{
            @"type": @"error",
            @"targetId": self.activeVoiceTargetId,
            @"error": startErr.localizedDescription ?: @"无法启动麦克风采集",
        } toWebView:targetWebView];
        [self stopNativeVoice];
        return;
    }

    [self startRecognitionTaskForGeneration:gen];
}

- (void)startNativeVoiceWithLocale:(NSString*)localeId
                          targetId:(NSString*)targetId
                       fromWebView:(WKWebView*)sourceWebView {
    __weak AppDelegate* weakSelf = self;
    __weak WKWebView* weakSourceWebView = sourceWebView ?: self.webView;
    [SFSpeechRecognizer requestAuthorization:^(SFSpeechRecognizerAuthorizationStatus status) {
        dispatch_async(dispatch_get_main_queue(), ^{
            AppDelegate* strongSelf = weakSelf;
            if (!strongSelf) return;
            WKWebView* targetWebView = weakSourceWebView ?: strongSelf.webView;
            if (status != SFSpeechRecognizerAuthorizationStatusAuthorized) {
                [strongSelf emitVoiceEvent:@{
                    @"type": @"error",
                    @"targetId": targetId ?: @"",
                    @"error": @"未授予语音识别权限，请在「系统设置 → 隐私与安全性 → 语音识别 & 麦克风」中允许 Stellaris Council。",
                } toWebView:targetWebView];
                return;
            }
            [AVCaptureDevice requestAccessForMediaType:AVMediaTypeAudio completionHandler:^(BOOL granted) {
                dispatch_async(dispatch_get_main_queue(), ^{
                    AppDelegate* s2 = weakSelf;
                    if (!s2) return;
                    WKWebView* dest = weakSourceWebView ?: s2.webView;
                    if (!granted) {
                        [s2 emitVoiceEvent:@{
                            @"type": @"error",
                            @"targetId": targetId ?: @"",
                            @"error": @"未授予麦克风权限，请在「系统设置 → 隐私与安全性 → 麦克风」中允许 Stellaris Council。",
                        } toWebView:dest];
                        return;
                    }
                    [s2 beginRecognitionWithLocale:localeId targetId:targetId fromWebView:dest];
                });
            }];
        });
    }];
}

- (void)userContentController:(WKUserContentController*)controller
      didReceiveScriptMessage:(WKScriptMessage*)message {
    (void)controller;
    if (![message.body isKindOfClass:[NSDictionary class]]) return;
    NSDictionary* body = (NSDictionary*)message.body;
    NSString* action = [body[@"action"] isKindOfClass:[NSString class]] ? body[@"action"] : @"";

    if ([message.name isEqualToString:@"voiceInput"]) {
        if ([action isEqualToString:@"start"]) {
            NSString* locale = [body[@"locale"] isKindOfClass:[NSString class]] ? body[@"locale"] : @"zh-CN";
            NSString* targetId = [body[@"targetId"] isKindOfClass:[NSString class]] ? body[@"targetId"] : @"";
            [self startNativeVoiceWithLocale:locale targetId:targetId fromWebView:message.webView];
        } else if ([action isEqualToString:@"stop"]) {
            [self stopNativeVoice];
        }
        return;
    }

    if ([message.name isEqualToString:@"windowMode"]) {
        if ([action isEqualToString:@"toggleCompact"]) {
            [self toggleCompactMode:nil];
        } else if ([action isEqualToString:@"showMain"]) {
            [self showMainMode];
        } else if ([action isEqualToString:@"showCompact"]) {
            [self showCompactMode];
        }
        return;
    }
}

- (void)setupMenus {
    NSMenu* mainMenu = [[NSMenu alloc] init];

    NSMenuItem* appItem = [[NSMenuItem alloc] init];
    NSMenu* appMenu = [[NSMenu alloc] initWithTitle:@"Stellaris Council"];
    [appMenu addItemWithTitle:@"关于 Stellaris Council" action:@selector(orderFrontStandardAboutPanel:) keyEquivalent:@""];
    [appMenu addItem:[NSMenuItem separatorItem]];
    [appMenu addItemWithTitle:@"退出 Stellaris Council" action:@selector(terminate:) keyEquivalent:@"q"];
    [appItem setSubmenu:appMenu];
    [mainMenu addItem:appItem];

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

    NSMenuItem* viewItem = [[NSMenuItem alloc] init];
    NSMenu* viewMenu = [[NSMenu alloc] initWithTitle:@"视图"];
    NSMenuItem* toggleCompactItem = [[NSMenuItem alloc] initWithTitle:@"切换悬浮精简 HUD" action:@selector(toggleCompactMode:) keyEquivalent:@"H"];
    toggleCompactItem.keyEquivalentModifierMask = (NSEventModifierFlagCommand | NSEventModifierFlagShift);
    toggleCompactItem.target = self;
    [viewMenu addItem:toggleCompactItem];
    [viewMenu addItem:[NSMenuItem separatorItem]];
    NSMenuItem* reloadItem = [[NSMenuItem alloc] initWithTitle:@"重新加载控制台" action:@selector(reloadWebView:) keyEquivalent:@"r"];
    reloadItem.target = self;
    [viewMenu addItem:reloadItem];
    [viewItem setSubmenu:viewMenu];
    [mainMenu addItem:viewItem];

    [NSApp setMainMenu:mainMenu];
}

- (WKWebView*)createConfiguredWebViewWithFrame:(NSRect)frame {
    WKWebViewConfiguration* config = [[WKWebViewConfiguration alloc] init];
    WKUserContentController* ucc = [[WKUserContentController alloc] init];
    [ucc addScriptMessageHandler:self name:@"voiceInput"];
    [ucc addScriptMessageHandler:self name:@"windowMode"];
    WKUserScript* flagScript = [[WKUserScript alloc]
        initWithSource:@"window.__STELLARIS_NATIVE_VOICE__ = true; window.__STELLARIS_NATIVE_HUD__ = true;"
         injectionTime:WKUserScriptInjectionTimeAtDocumentStart
      forMainFrameOnly:YES];
    [ucc addUserScript:flagScript];
    config.userContentController = ucc;

    WKWebView* wv = [[WKWebView alloc] initWithFrame:frame configuration:config];
    wv.navigationDelegate = self;
    wv.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
    return wv;
}

- (void)ensureCompactPanel {
    if (self.compactPanel && self.compactWebView) return;

    CGFloat width = 420.0;
    CGFloat height = 640.0;
    NSScreen* screen = (self.window && self.window.screen) ? self.window.screen : [NSScreen mainScreen];
    NSRect visible = screen ? screen.visibleFrame : NSMakeRect(0, 0, 1440, 900);
    CGFloat margin = 16.0;
    CGFloat x = NSMaxX(visible) - width - margin;
    CGFloat y = NSMinY(visible) + MAX(margin, (NSHeight(visible) - height) * 0.5);
    NSRect panelFrame = NSMakeRect(x, y, width, height);

    NSWindowStyleMask styleMask = (NSWindowStyleMaskTitled |
                                   NSWindowStyleMaskClosable |
                                   NSWindowStyleMaskResizable |
                                   NSWindowStyleMaskNonactivatingPanel |
                                   NSWindowStyleMaskUtilityWindow);

    NSPanel* panel = [[NSPanel alloc] initWithContentRect:panelFrame
                                                styleMask:styleMask
                                                  backing:NSBackingStoreBuffered
                                                    defer:NO];
    panel.title = [NSString stringWithFormat:@"Stellaris Council HUD (:%d)", self.port];
    panel.level = NSFloatingWindowLevel;
    panel.collectionBehavior = (NSWindowCollectionBehaviorCanJoinAllSpaces |
                                NSWindowCollectionBehaviorFullScreenAuxiliary);
    panel.floatingPanel = YES;
    panel.hidesOnDeactivate = NO;
    panel.releasedWhenClosed = NO;
    panel.minSize = NSMakeSize(360.0, 460.0);
    panel.delegate = self;

    self.compactWebView = [self createConfiguredWebViewWithFrame:NSMakeRect(0, 0, width, height)];
    panel.contentView = self.compactWebView;
    self.compactPanel = panel;

    NSURL* url = [NSURL URLWithString:[NSString stringWithFormat:@"http://127.0.0.1:%d/?compact=1", self.port]];
    [self.compactWebView loadRequest:[NSURLRequest requestWithURL:url]];
}

- (void)showCompactMode {
    [self ensureCompactPanel];
    if (self.activeVoiceWebView == self.webView && self.isRecording) {
        [self stopNativeVoice];
    }
    if (self.window && self.window.isVisible) {
        [self.window orderOut:nil];
    }
    [self.compactPanel makeKeyAndOrderFront:nil];
}

- (void)showMainMode {
    if (self.activeVoiceWebView == self.compactWebView && self.isRecording) {
        [self stopNativeVoice];
    }
    if (self.compactPanel && self.compactPanel.isVisible) {
        [self.compactPanel orderOut:nil];
    }
    if (self.window) {
        [self.window makeKeyAndOrderFront:nil];
        [NSApp activateIgnoringOtherApps:YES];
    }
}

- (void)toggleCompactMode:(id)sender {
    (void)sender;
    if (self.compactPanel && self.compactPanel.isVisible) {
        [self showMainMode];
    } else {
        [self showCompactMode];
    }
}

- (BOOL)windowShouldClose:(NSWindow*)sender {
    if (sender == self.compactPanel) {
        if (self.activeVoiceWebView == self.compactWebView && self.isRecording) {
            [self stopNativeVoice];
        }
        [self.compactPanel orderOut:nil];
        if (self.window && !self.window.isVisible) {
            [self.window makeKeyAndOrderFront:nil];
            [NSApp activateIgnoringOtherApps:YES];
        }
        return NO;
    }
    return YES;
}

- (void)openParadoxLauncher:(id)sender {
    (void)sender;
    if (self.window && !self.window.isVisible) {
        [self showMainMode];
    }
    [self.webView evaluateJavaScript:@"if (window._openLauncher) window._openLauncher();" completionHandler:nil];
}

- (void)syncSnapshot:(id)sender {
    (void)sender;
    WKWebView* target = (self.compactPanel && self.compactPanel.isVisible && self.compactWebView)
        ? self.compactWebView
        : self.webView;
    [target evaluateJavaScript:@"document.getElementById('btnSync')?.click();" completionHandler:nil];
}

- (void)reloadWebView:(id)sender {
    (void)sender;
    [self.webView reload];
    if (self.compactWebView) {
        [self.compactWebView reload];
    }
}

- (int)startOrAttachBackend {
    for (int candidate = 8765; candidate <= 8775; ++candidate) {
        if (IsUpdatedCouncilRunning(candidate)) {
            return candidate;
        }
    }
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

    NSRect frame = NSMakeRect(0, 0, 1420, 880);
    self.window = [[NSWindow alloc]
        initWithContentRect:frame
                  styleMask:(NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskResizable)
                    backing:NSBackingStoreBuffered
                      defer:NO];
    self.window.title = [NSString stringWithFormat:@"Stellaris Council — 帝国议会与 Paradox 启动台 (:%d)", self.port];
    self.window.releasedWhenClosed = NO;
    self.window.delegate = self;
    [self.window center];

    self.webView = [self createConfiguredWebViewWithFrame:frame];
    self.window.contentView = self.webView;

    NSURL* url = [NSURL URLWithString:[NSString stringWithFormat:@"http://127.0.0.1:%d/", self.port]];
    [self.webView loadRequest:[NSURLRequest requestWithURL:url]];
    [self.window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
}

- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication*)sender {
    (void)sender;
    if (self.compactPanel && self.compactPanel.isVisible) {
        return NO;
    }
    if (self.window && self.window.isVisible) {
        return NO;
    }
    return YES;
}

- (void)applicationWillTerminate:(NSNotification*)notification {
    (void)notification;
    [self stopNativeVoice];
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
