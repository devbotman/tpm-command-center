import { useState, useCallback, useEffect, useRef } from "react";

const PRESETS = {
  "Midnight Blue (Current)": {
    bg: "#080a0f", bg2: "#0e1117", bg3: "#141820", bg4: "#1c2230",
    border: "#1e2637", border2: "#2a3650",
    text: "#dce4f5", text2: "#7d8fa8", text3: "#404e65",
    accent: "#5b9cf6", green: "#34d399", amber: "#fbbf24", red: "#f87171",
    purple: "#a78bfa", teal: "#2dd4bf",
    font: "'Syne', sans-serif", mono: "'DM Mono', monospace",
    logoMark: "TPM Command", logoName: "Your Name", logoSub: "Job Search Command Center",
  },
  "Obsidian Ember": {
    bg: "#0c0a09", bg2: "#1a1613", bg3: "#231e1a", bg4: "#2e2822",
    border: "#3a312a", border2: "#504537",
    text: "#f5ede4", text2: "#a8957f", text3: "#5e5244",
    accent: "#e87b35", green: "#59c96a", amber: "#e8b74a", red: "#e85858",
    purple: "#c487e8", teal: "#4abfb0",
    font: "'Syne', sans-serif", mono: "'DM Mono', monospace",
    logoMark: "TPM Command", logoName: "Your Name", logoSub: "Job Search Command Center",
  },
  "Arctic Frost": {
    bg: "#f4f6f9", bg2: "#ffffff", bg3: "#ebeef3", bg4: "#dce1e9",
    border: "#d0d5de", border2: "#b8bfcc",
    text: "#1a1f2e", text2: "#5a6376", text3: "#8c95a8",
    accent: "#2563eb", green: "#16a34a", amber: "#d97706", red: "#dc2626",
    purple: "#7c3aed", teal: "#0d9488",
    font: "'Syne', sans-serif", mono: "'DM Mono', monospace",
    logoMark: "TPM Command", logoName: "Your Name", logoSub: "Job Search Command Center",
  },
  "Cyberpunk Neon": {
    bg: "#0a0014", bg2: "#120022", bg3: "#1a0032", bg4: "#230045",
    border: "#2d1058", border2: "#451880",
    text: "#e8d5ff", text2: "#9678c4", text3: "#5a3d7a",
    accent: "#ff2ecb", green: "#00ff87", amber: "#ffe033", red: "#ff3355",
    purple: "#bf5af2", teal: "#00e5ff",
    font: "'Syne', sans-serif", mono: "'DM Mono', monospace",
    logoMark: "TPM Command", logoName: "Your Name", logoSub: "Job Search Command Center",
  },
  "Forest Terminal": {
    bg: "#0b110d", bg2: "#111a14", bg3: "#172219", bg4: "#1e2c21",
    border: "#263a29", border2: "#345038",
    text: "#c8e6cc", text2: "#6d9a73", text3: "#3e5c42",
    accent: "#3ddc84", green: "#4ade80", amber: "#facc15", red: "#f87171",
    purple: "#a78bfa", teal: "#5eead4",
    font: "'Syne', sans-serif", mono: "'DM Mono', monospace",
    logoMark: "TPM Command", logoName: "Your Name", logoSub: "Job Search Command Center",
  },
  "Warm Slate": {
    bg: "#111113", bg2: "#19191d", bg3: "#212126", bg4: "#2b2b31",
    border: "#35353d", border2: "#47474f",
    text: "#ededf0", text2: "#8e8e9a", text3: "#55555f",
    accent: "#7c8aff", green: "#6dd58c", amber: "#ffc266", red: "#ff7a7a",
    purple: "#c49cff", teal: "#5cd3c5",
    font: "'Syne', sans-serif", mono: "'DM Mono', monospace",
    logoMark: "TPM Command", logoName: "Your Name", logoSub: "Job Search Command Center",
  },
  "Sand Dune": {
    bg: "#f7f3ee", bg2: "#ffffff", bg3: "#ece6dd", bg4: "#ddd4c7",
    border: "#cec3b3", border2: "#b8aa96",
    text: "#2c2416", text2: "#6e6050", text3: "#9c8e7c",
    accent: "#b47028", green: "#3c8c50", amber: "#c48820", red: "#c04040",
    purple: "#7b5ea7", teal: "#30887c",
    font: "'Syne', sans-serif", mono: "'DM Mono', monospace",
    logoMark: "TPM Command", logoName: "Your Name", logoSub: "Job Search Command Center",
  },
};

const FONT_OPTIONS = [
  { label: "Syne", value: "'Syne', sans-serif" },
  { label: "Space Grotesk", value: "'Space Grotesk', sans-serif" },
  { label: "JetBrains Mono", value: "'JetBrains Mono', monospace" },
  { label: "Work Sans", value: "'Work Sans', sans-serif" },
  { label: "Outfit", value: "'Outfit', sans-serif" },
  { label: "Rubik", value: "'Rubik', sans-serif" },
  { label: "Overpass", value: "'Overpass', sans-serif" },
  { label: "Barlow", value: "'Barlow', sans-serif" },
  { label: "Source Sans 3", value: "'Source Sans 3', sans-serif" },
  { label: "Noto Sans", value: "'Noto Sans', sans-serif" },
];

const MONO_OPTIONS = [
  { label: "DM Mono", value: "'DM Mono', monospace" },
  { label: "JetBrains Mono", value: "'JetBrains Mono', monospace" },
  { label: "Fira Code", value: "'Fira Code', monospace" },
  { label: "IBM Plex Mono", value: "'IBM Plex Mono', monospace" },
  { label: "Source Code Pro", value: "'Source Code Pro', monospace" },
];

function hexToHsl(hex) {
  let r = parseInt(hex.slice(1,3),16)/255;
  let g = parseInt(hex.slice(3,5),16)/255;
  let b = parseInt(hex.slice(5,7),16)/255;
  let max=Math.max(r,g,b), min=Math.min(r,g,b);
  let h,s,l=(max+min)/2;
  if(max===min){h=s=0;}else{
    let d=max-min; s=l>0.5?d/(2-max-min):d/(max+min);
    switch(max){case r:h=((g-b)/d+(g<b?6:0))/6;break;case g:h=((b-r)/d+2)/6;break;default:h=((r-g)/d+4)/6;}
  }
  return [Math.round(h*360),Math.round(s*100),Math.round(l*100)];
}

function isLight(hex) {
  const [,,l] = hexToHsl(hex);
  return l > 55;
}

function ColorInput({label, value, onChange}) {
  return (
    <div style={{display:"flex",alignItems:"center",gap:8,marginBottom:6}}>
      <input type="color" value={value} onChange={e=>onChange(e.target.value)}
        style={{width:28,height:28,border:"none",borderRadius:4,cursor:"pointer",padding:0,background:"none"}} />
      <span style={{fontSize:12,color:"var(--color-text-secondary)",minWidth:60}}>{label}</span>
      <input type="text" value={value} onChange={e=>onChange(e.target.value)}
        style={{width:76,fontSize:11,fontFamily:"var(--font-mono)",padding:"3px 6px",borderRadius:4,
          border:"0.5px solid var(--color-border-tertiary)",background:"var(--color-background-secondary)",color:"var(--color-text-primary)"}} />
    </div>
  );
}

function Section({title, children, defaultOpen=true}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div style={{marginBottom:12}}>
      <div onClick={()=>setOpen(!open)}
        style={{fontSize:11,fontWeight:500,letterSpacing:"0.06em",textTransform:"uppercase",
          color:"var(--color-text-tertiary)",cursor:"pointer",padding:"8px 0",
          display:"flex",alignItems:"center",gap:6,userSelect:"none"}}>
        <span style={{transform:open?"rotate(90deg)":"rotate(0deg)",transition:"transform 0.15s",fontSize:10}}>▶</span>
        {title}
      </div>
      {open && <div style={{paddingLeft:4}}>{children}</div>}
    </div>
  );
}

function DashPreview({t}) {
  const isDark = !isLight(t.bg);
  const dimAccent = t.accent + "22";
  const dimGreen = t.green + "22";
  const dimAmber = t.amber + "22";
  const dimRed = t.red + "22";

  return (
    <div style={{
      display:"grid",gridTemplateColumns:"160px 1fr",height:480,
      borderRadius:12,overflow:"hidden",
      border:`1px solid ${t.border}`,background:t.bg,fontFamily:t.font,fontSize:11,color:t.text,
    }}>
      {/* Sidebar */}
      <div style={{background:t.bg2,borderRight:`1px solid ${t.border}`,display:"flex",flexDirection:"column",overflow:"hidden"}}>
        <div style={{padding:"14px 12px",borderBottom:`1px solid ${t.border}`}}>
          <div style={{fontSize:9,fontWeight:700,letterSpacing:"0.12em",color:t.accent,textTransform:"uppercase"}}>{t.logoMark}</div>
          <div style={{fontSize:12,fontWeight:700,marginTop:3,color:t.text}}>{t.logoName}</div>
          <div style={{fontSize:9,color:t.text3,marginTop:1}}>{t.logoSub}</div>
        </div>
        <div style={{padding:"8px 6px",flex:1}}>
          <div style={{fontSize:8,fontWeight:600,letterSpacing:"0.1em",textTransform:"uppercase",color:t.text3,padding:"8px 6px 4px"}}>Overview</div>
          {["Dashboard","Resume Tailor","Cover Letter","Interview Prep","Job Digest"].map((n,i)=>(
            <div key={n} style={{
              padding:"6px 8px",borderRadius:6,fontSize:10,color:i===0?t.accent:t.text2,
              background:i===0?dimAccent:"transparent",marginBottom:1,cursor:"default",
              border:i===0?`1px solid ${t.accent}33`:"1px solid transparent",
            }}>{n}</div>
          ))}
          <div style={{fontSize:8,fontWeight:600,letterSpacing:"0.1em",textTransform:"uppercase",color:t.text3,padding:"8px 6px 4px",marginTop:4}}>Tools</div>
          {["AI Chat","Agents","Admin / Code"].map(n=>(
            <div key={n} style={{padding:"6px 8px",borderRadius:6,fontSize:10,color:t.text2,marginBottom:1}}>{n}</div>
          ))}
        </div>
        <div style={{padding:"10px 10px",borderTop:`1px solid ${t.border}`}}>
          <div style={{display:"flex",alignItems:"center",gap:6}}>
            <div style={{width:6,height:6,borderRadius:"50%",background:t.green,boxShadow:`0 0 6px ${t.green}`}} />
            <span style={{fontSize:10,color:t.text2}}>Ollama running</span>
          </div>
          <div style={{fontSize:9,color:t.text3,marginTop:3,fontFamily:t.mono}}>llama3.1:8b</div>
        </div>
      </div>

      {/* Main */}
      <div style={{padding:16,overflowY:"auto"}}>
        <div style={{display:"flex",justifyContent:"space-between",alignItems:"flex-start",marginBottom:16}}>
          <div>
            <div style={{fontSize:16,fontWeight:700}}>Command Center</div>
            <div style={{fontSize:10,color:t.text2,marginTop:2}}>Your TPM job search at a glance</div>
          </div>
          <div style={{display:"flex",gap:6}}>
            <div style={{padding:"4px 10px",borderRadius:6,border:`1px solid ${t.border2}`,fontSize:9,color:t.text2,cursor:"default"}}>Run scraper</div>
            <div style={{padding:"4px 10px",borderRadius:6,background:t.accent,fontSize:9,color:"#fff",cursor:"default"}}>Score new jobs</div>
          </div>
        </div>

        {/* Metrics */}
        <div style={{display:"grid",gridTemplateColumns:"repeat(5,1fr)",gap:8,marginBottom:14}}>
          {[
            {n:"247",l:"Total found",c:t.accent},
            {n:"12",l:"New today",c:t.green},
            {n:"8",l:"Applied",c:t.purple},
            {n:"3",l:"Interviews",c:t.amber},
            {n:"1",l:"Offers",c:t.teal},
          ].map(m=>(
            <div key={m.l} style={{background:t.bg2,border:`1px solid ${t.border}`,borderRadius:10,padding:"12px 10px"}}>
              <div style={{fontSize:20,fontWeight:700,color:m.c,lineHeight:1}}>{m.n}</div>
              <div style={{fontSize:8,fontWeight:600,letterSpacing:"0.06em",textTransform:"uppercase",color:t.text3,marginTop:4}}>{m.l}</div>
            </div>
          ))}
        </div>

        {/* Funnel */}
        <div style={{display:"flex",gap:3,alignItems:"flex-end",height:48,marginBottom:24}}>
          {[
            {h:48,c:t.accent,n:"247",l:"Found"},
            {h:18,c:t.green,n:"8",l:"Applied"},
            {h:10,c:t.amber,n:"3",l:"Interview"},
            {h:6,c:t.teal,n:"1",l:"Offer"},
          ].map(b=>(
            <div key={b.l} style={{flex:1,position:"relative"}}>
              <div style={{height:b.h,background:b.c+"1a",border:`1px solid ${b.c}33`,borderRadius:"3px 3px 0 0"}} />
              <div style={{position:"absolute",top:-14,width:"100%",textAlign:"center",fontSize:9,fontWeight:600,color:b.c}}>{b.n}</div>
              <div style={{textAlign:"center",fontSize:8,color:t.text3,marginTop:3}}>{b.l}</div>
            </div>
          ))}
        </div>

        {/* Recent table */}
        <div style={{background:t.bg2,border:`1px solid ${t.border}`,borderRadius:10,overflow:"hidden"}}>
          <table style={{width:"100%",borderCollapse:"collapse",fontSize:10}}>
            <thead>
              <tr style={{borderBottom:`1px solid ${t.border}`}}>
                {["Company","Role","Date","Status"].map(h=>(
                  <th key={h} style={{padding:"7px 10px",textAlign:"left",fontSize:8,fontWeight:600,
                    letterSpacing:"0.06em",textTransform:"uppercase",color:t.text3}}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {[
                {co:"Google",role:"Senior TPM, Cloud Infra",d:"Mar 14",s:"new"},
                {co:"Amazon",role:"Technical Program Manager, AWS",d:"Mar 14",s:"applied"},
                {co:"Microsoft",role:"Principal TPM",d:"Mar 13",s:"interview"},
                {co:"Meta",role:"TPM, Reality Labs",d:"Mar 13",s:"new"},
              ].map((r,i)=>{
                const sc = {new:t.accent,applied:t.green,interview:t.amber,offer:t.teal,rejected:t.red};
                const sd = {new:dimAccent,applied:dimGreen,interview:dimAmber,offer:t.teal+"22",rejected:dimRed};
                return (
                  <tr key={i} style={{borderBottom:i<3?`1px solid ${t.border}`:"none"}}>
                    <td style={{padding:"8px 10px",fontWeight:600}}>{r.co}</td>
                    <td style={{padding:"8px 10px",color:t.text2}}>{r.role}</td>
                    <td style={{padding:"8px 10px",color:t.text3}}>{r.d}</td>
                    <td style={{padding:"8px 10px"}}>
                      <span style={{fontSize:9,fontWeight:600,padding:"2px 8px",borderRadius:12,
                        background:sd[r.s],color:sc[r.s]}}>{r.s}</span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

export default function ThemeCustomizer() {
  const [theme, setTheme] = useState({...PRESETS["Midnight Blue (Current)"]});
  const [copied, setCopied] = useState(false);
  const [activePreset, setActivePreset] = useState("Midnight Blue (Current)");

  const set = useCallback((key, val) => {
    setTheme(prev => ({...prev, [key]: val}));
    setActivePreset("");
  }, []);

  const applyPreset = useCallback((name) => {
    const p = PRESETS[name];
    if (p) {
      setTheme({...p, logoMark: theme.logoMark, logoName: theme.logoName, logoSub: theme.logoSub});
      setActivePreset(name);
    }
  }, [theme.logoMark, theme.logoName, theme.logoSub]);

  const cssOutput = `:root{
  --bg:${theme.bg};--bg2:${theme.bg2};--bg3:${theme.bg3};--bg4:${theme.bg4};--bg5:${theme.bg4};
  --border:${theme.border};--border2:${theme.border2};--border3:${theme.border2};
  --text:${theme.text};--text2:${theme.text2};--text3:${theme.text3};--text4:${theme.text3};
  --accent:${theme.accent};--accent-dim:${theme.accent}18;--accent-glow:${theme.accent}1e;
  --green:${theme.green};--green-dim:${theme.green}18;
  --amber:${theme.amber};--amber-dim:${theme.amber}18;
  --red:${theme.red};--red-dim:${theme.red}18;
  --purple:${theme.purple};--purple-dim:${theme.purple}18;
  --teal:${theme.teal};--teal-dim:${theme.teal}18;
  --r:8px;--rl:14px;--rxl:20px;
  --font:${theme.font};--mono:${theme.mono};
}`;

  const handleCopy = () => {
    navigator.clipboard.writeText(cssOutput);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const sidebarTexts = `<!-- Update sidebar text in dashboard.html -->
<div class="sb-logo-mark">${theme.logoMark}</div>
<div class="sb-logo-name">${theme.logoName}</div>
<div class="sb-logo-sub">${theme.logoSub}</div>`;

  return (
    <div style={{display:"grid",gridTemplateColumns:"280px 1fr",gap:16,minHeight:520}}>
      {/* Controls */}
      <div style={{overflowY:"auto",maxHeight:600,paddingRight:8}}>
        <Section title="Presets">
          <div style={{display:"flex",flexWrap:"wrap",gap:4}}>
            {Object.entries(PRESETS).map(([name, p]) => (
              <button key={name} onClick={() => applyPreset(name)}
                style={{
                  padding:"4px 10px",borderRadius:16,fontSize:11,cursor:"pointer",
                  border: name===activePreset ? `1.5px solid var(--color-border-info)` : "0.5px solid var(--color-border-tertiary)",
                  background: name===activePreset ? "var(--color-background-info)" : "var(--color-background-secondary)",
                  color: name===activePreset ? "var(--color-text-info)" : "var(--color-text-secondary)",
                  fontWeight: name===activePreset ? 500 : 400,
                }}>
                <span style={{display:"inline-block",width:8,height:8,borderRadius:"50%",background:p.accent,marginRight:5,verticalAlign:"middle"}} />
                {name.split(" (")[0]}
              </button>
            ))}
          </div>
        </Section>

        <Section title="Backgrounds">
          <ColorInput label="Base" value={theme.bg} onChange={v=>set("bg",v)} />
          <ColorInput label="Surface" value={theme.bg2} onChange={v=>set("bg2",v)} />
          <ColorInput label="Elevated" value={theme.bg3} onChange={v=>set("bg3",v)} />
          <ColorInput label="Hover" value={theme.bg4} onChange={v=>set("bg4",v)} />
        </Section>

        <Section title="Borders">
          <ColorInput label="Default" value={theme.border} onChange={v=>set("border",v)} />
          <ColorInput label="Strong" value={theme.border2} onChange={v=>set("border2",v)} />
        </Section>

        <Section title="Text">
          <ColorInput label="Primary" value={theme.text} onChange={v=>set("text",v)} />
          <ColorInput label="Secondary" value={theme.text2} onChange={v=>set("text2",v)} />
          <ColorInput label="Muted" value={theme.text3} onChange={v=>set("text3",v)} />
        </Section>

        <Section title="Accent colors">
          <ColorInput label="Accent" value={theme.accent} onChange={v=>set("accent",v)} />
          <ColorInput label="Green" value={theme.green} onChange={v=>set("green",v)} />
          <ColorInput label="Amber" value={theme.amber} onChange={v=>set("amber",v)} />
          <ColorInput label="Red" value={theme.red} onChange={v=>set("red",v)} />
          <ColorInput label="Purple" value={theme.purple} onChange={v=>set("purple",v)} />
          <ColorInput label="Teal" value={theme.teal} onChange={v=>set("teal",v)} />
        </Section>

        <Section title="Typography">
          <div style={{marginBottom:8}}>
            <label style={{fontSize:11,color:"var(--color-text-tertiary)",display:"block",marginBottom:4}}>UI font</label>
            <select value={theme.font} onChange={e=>set("font",e.target.value)} style={{width:"100%",fontSize:12}}>
              {FONT_OPTIONS.map(f=><option key={f.value} value={f.value}>{f.label}</option>)}
            </select>
          </div>
          <div>
            <label style={{fontSize:11,color:"var(--color-text-tertiary)",display:"block",marginBottom:4}}>Mono font</label>
            <select value={theme.mono} onChange={e=>set("mono",e.target.value)} style={{width:"100%",fontSize:12}}>
              {MONO_OPTIONS.map(f=><option key={f.value} value={f.value}>{f.label}</option>)}
            </select>
          </div>
        </Section>

        <Section title="Sidebar text">
          <div style={{marginBottom:6}}>
            <label style={{fontSize:11,color:"var(--color-text-tertiary)",display:"block",marginBottom:3}}>Logo mark</label>
            <input value={theme.logoMark} onChange={e=>set("logoMark",e.target.value)}
              style={{width:"100%",fontSize:12,padding:"4px 8px",borderRadius:4,
                border:"0.5px solid var(--color-border-tertiary)",background:"var(--color-background-secondary)",color:"var(--color-text-primary)"}} />
          </div>
          <div style={{marginBottom:6}}>
            <label style={{fontSize:11,color:"var(--color-text-tertiary)",display:"block",marginBottom:3}}>Name</label>
            <input value={theme.logoName} onChange={e=>set("logoName",e.target.value)}
              style={{width:"100%",fontSize:12,padding:"4px 8px",borderRadius:4,
                border:"0.5px solid var(--color-border-tertiary)",background:"var(--color-background-secondary)",color:"var(--color-text-primary)"}} />
          </div>
          <div>
            <label style={{fontSize:11,color:"var(--color-text-tertiary)",display:"block",marginBottom:3}}>Subtitle</label>
            <input value={theme.logoSub} onChange={e=>set("logoSub",e.target.value)}
              style={{width:"100%",fontSize:12,padding:"4px 8px",borderRadius:4,
                border:"0.5px solid var(--color-border-tertiary)",background:"var(--color-background-secondary)",color:"var(--color-text-primary)"}} />
          </div>
        </Section>
      </div>

      {/* Preview + Export */}
      <div>
        <DashPreview t={theme} />

        <div style={{marginTop:12,display:"flex",gap:8}}>
          <button onClick={handleCopy}
            style={{padding:"6px 16px",borderRadius:8,fontSize:12,cursor:"pointer",fontWeight:500,
              border: copied ? "0.5px solid var(--color-border-success)" : "0.5px solid var(--color-border-tertiary)",
              background: copied ? "var(--color-background-success)" : "var(--color-background-secondary)",
              color: copied ? "var(--color-text-success)" : "var(--color-text-primary)"}}>
            {copied ? "Copied CSS variables" : "Copy :root CSS"}
          </button>
          <button onClick={() => {navigator.clipboard.writeText(sidebarTexts);}}
            style={{padding:"6px 16px",borderRadius:8,fontSize:12,cursor:"pointer",
              border:"0.5px solid var(--color-border-tertiary)",background:"var(--color-background-secondary)",color:"var(--color-text-secondary)"}}>
            Copy sidebar HTML
          </button>
        </div>

        <details style={{marginTop:12}}>
          <summary style={{fontSize:12,color:"var(--color-text-secondary)",cursor:"pointer"}}>View generated CSS</summary>
          <pre style={{
            marginTop:8,padding:12,borderRadius:8,fontSize:11,lineHeight:1.6,
            fontFamily:"var(--font-mono)",whiteSpace:"pre-wrap",
            background:"var(--color-background-secondary)",
            border:"0.5px solid var(--color-border-tertiary)",
            color:"var(--color-text-primary)"
          }}>{cssOutput}</pre>
        </details>
      </div>
    </div>
  );
}
