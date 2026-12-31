import { moon, random } from './moon.mjs';
import { count } from '../src/orbit.mjs';

const tilt = 0.251, ca = Math.cos(tilt), sa = Math.sin(tilt), squash = 0.31;
const colors = ['#670314','#ac081e','#e30825','#fa1731','#ff3343','#ff746b','#ffe0cf'];

export class Sky {
  constructor(canvas, makeCanvas, orbit) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d', {alpha: false});
    this.orbit = orbit;
    this.makeCanvas = makeCanvas;
    const rand = random(90391);
    this.dust = Array.from({length:count}, () => {
      const l = rand()**1.6;
      return {height: (rand()+rand()-1)*(rand()<0.90?0.17:0.51),
        color: Math.floor(6.12*l), size: 0.006 + 0.014*rand() + 0.009*l,
        phase: rand()*6.28, streak: rand()**1.8*0.054};
    });
    this.stars = Array.from({length:520}, () => ({
      x:rand(), y:rand(), l:rand()**2, phase:rand()*6.28
    }));
  }
  resize(width, height, ratio=1) {
    const w = this.canvas.width = Math.round(width*ratio);
    const h = this.canvas.height = Math.round(height*ratio);
    this.R = Math.min(w*0.117, h*0.267);
    const n = Math.round(Math.max(200, Math.min(760, this.R*2.8)));
    this.sphere = moon(this.makeCanvas(n,n), n, Math.max(3.5, n/82));
    const back = this.back = this.makeCanvas(w,h);
    const c=back.getContext('2d');
    const img=c.createImageData(w,h);
    const rand=random(14335);
    for (let i=0; i<img.data.length; i+=4) {
      const v=8+rand()*5;
      img.data[i]=v+0.5;
      img.data[i+1]=v-0.5;
      img.data[i+2]=v;
      img.data[i+3]=255;
    }
    c.putImageData(img,0,0);
    this.draw();
  }
  world(px, py) {
    const x = (px-0.5)*this.canvas.width/this.R;
    const y = (py-0.5)*this.canvas.height/this.R;
    return [x*ca-y*sa, (x*sa+y*ca)/squash];
  }
  draw() {
    const {ctx:c, R, orbit} = this;
    const {width:w,height:h}=this.canvas;
    const state=orbit.engine.state, time=orbit.time;
    const [cx,cy] = orbit.center;
    c.drawImage(this.back,0,0);
    c.fillStyle = '#fff6e5';
    for (const s of this.stars) {
      const size = Math.max(1,(0.35+s.l*1.43)*R/93);
      c.globalAlpha = (0.18+0.72*s.l)*(0.84+0.16*Math.sin(time*1.3+s.phase));
      const x=s.x*w-cx*s.l*R*0.032, y=s.y*h-cy*s.l*R*0.01;
      c.fillRect(x,y,size,size);
      if (s.l>0.973) {
        c.globalAlpha *= 0.48;
        c.fillRect(x-2*size,y+size*0.35,5*size,size*0.28);
        c.fillRect(x+size*0.35,y-2*size,size*0.28,5*size);
      }
    }
    c.globalAlpha = 1;
    c.save();
    c.translate(w/2,h/2);
    c.scale(R,R);
    c.rotate(-tilt);
    c.translate(cx,cy*squash);
    const halo=c.createRadialGradient(0,0,0.6,0,0,1.85);
    halo.addColorStop(0,'#c4002145');
    halo.addColorStop(1,'#84001500');
    c.fillStyle=halo;
    c.fillRect(-2,-2,4,4);
    c.save();
    c.scale(1,0.26);
    const haze=c.createRadialGradient(0,0,0.75,0,0,4);
    haze.addColorStop(0,'#a4001d00');
    haze.addColorStop(0.42,'#d0001822');
    haze.addColorStop(1,'#ac001600');
    c.fillStyle=haze;
    c.fillRect(-4,-4,8,8);
    c.restore();
    // Back half of the ring, opaque moon, then the near half.
    for (let layer=0; layer<=1; layer++) {
      if (layer===1) {
        c.save();
        c.rotate(tilt);
        c.imageSmoothingQuality = 'high';
        c.drawImage(this.sphere, -1,-1,2,2);
        c.restore();
      }
      c.globalCompositeOperation='lighter';
      for (let i=0; i<count; i++) {
        const k=i*4;
        const dx=state[k]-cx, depth=state[k+1]-cy;
        if ((depth>=0 ? 1 : 0) !== layer) continue;
        const star=this.dust[i];
        const y=depth*squash + star.height*Math.sin(star.phase+0.9*time);
        const size=star.size*(1+0.067*depth);
        const age=orbit.age[i];
        const opacity=Math.max(0, Math.min(1,age*3,(19-age)*2,(64-dx*dx-depth*depth)/16));
        c.fillStyle=colors[star.color];
        c.globalAlpha=opacity;
        c.fillRect(dx-size/2,y-size/2,size,size);
        if (star.streak>0.009) {
          c.strokeStyle=colors[star.color];
          c.globalAlpha=opacity*0.55;
          c.lineWidth=size*0.45;
          c.beginPath();
          c.moveTo(dx,y);
          c.lineTo(dx-star.streak*state[k+2], y-star.streak*state[k+3]*squash);
          c.stroke();
        }
      }
      c.globalAlpha=1;
      c.globalCompositeOperation='source-over';
    }
    c.restore();
  }
}
